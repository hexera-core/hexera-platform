"""INT-tmp14 .. INT-tmp21: the hex core's internal run-ending stops made LOCAL, on synthetic shapes (the heavy steps -
the CAD kernel, the wrap program, the mesher - faked where a real shape would need the lab machine)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import numpy as np
import pytest

from meshpipeline.cad.stl_io import _box_triangles, read_stl_solids, write_stl_binary


# ---------------------------------------------------------------------------------- INT-tmp14: the plane tie ----
def _decl(name, role, near_mm, **size):
    return {"name": name, "type": role, "near_mm": list(near_mm), **size}


def _two_faced_record(*, normals: bool):
    # two 100 x 300 mm mouths 25 mm apart along z, facing opposite ways; their centres 15 mm apart - a hint 130 mm off
    # to the side is nearly as near to both (132 against 134 mm)
    ops = {"inlet": {"area": 0.03, "centroid": [-0.2174, -0.1625, -0.1960]},
           "outlet_1": {"area": 0.03, "centroid": [-0.2174, -0.1625, -0.2110]},
           "outlet_2": {"area": 0.004, "centroid": [0.0, 0.0, 0.117]}}
    if normals:
        ops["inlet"]["plane_normal"] = [0.0, 0.0, 1.0]
        ops["outlet_1"]["plane_normal"] = [0.0, 0.0, -1.0]
    stls = {"wall": "w.stl", **{k: f"{k}.stl" for k in ops}}
    return {"openings": ops, "stls": stls, "bbox_min": [-0.345, -0.35, -0.312], "bbox_max": [0.345, 0.24, 0.177]}


def _intake():
    return [_decl("inlet", "inlet", (-112.74, -81.74, -196.0), width_mm=300, height_mm=100),
            _decl("outlet_1", "outlet", (-112.74, -81.74, -211.0), width_mm=300, height_mm=100),
            _decl("outlet_2", "outlet", (0, 0, 117), diameter_mm=73), {"name": "wall", "type": "wall"}]


def test_a_hint_between_two_opposite_mouths_binds_the_one_whose_plane_it_lies_on():
    from meshpipeline.engines.port_binding import BindError, bind_intake
    with pytest.raises(BindError, match="decisively"):
        bind_intake(_two_faced_record(normals=False), _intake())
    out, wall, _note = bind_intake(_two_faced_record(normals=True), _intake())
    ports = {p["name"]: p["engine_key"] for p in out["binding"]["ports"]}
    assert ports == {"inlet": "inlet", "outlet_1": "outlet_1", "outlet_2": "outlet_2"} and wall == "wall"


def test_two_mouths_side_by_side_on_one_face_still_tie():
    from meshpipeline.engines.port_binding import _plane_pick
    two = [("a", (0.01, (0.0, 0.0, 0.0), None)), ("b", (0.01, (0.05, 0.0, 0.0), None))]
    ops = {"a": {"plane_normal": [0, 0, 1]}, "b": {"plane_normal": [0, 0, 1]}}
    assert _plane_pick((0.025, 0.0, 0.0), two, ops) is None          # both planes through the hint
    assert _plane_pick((0.025, 0.0, 0.0), two, {"a": {}, "b": {}}) is None   # no plane known: the tie stands
    ops2 = {"a": {"normal": [0, 0, 1]}, "b": {"normal": [1, 0, 0]}}
    two2 = [("a", (1e-4, (0, 0, 0), None)), ("b", (1e-4, (0.02, 0, 0), None))]
    assert _plane_pick((0.0, 0.0, 0.001), two2, ops2) == 0             # on a's plane, 20 mm off b's
    assert _plane_pick((0.02, 0.0, 0.01), two2, ops2) == 1             # on b's plane, 10 mm off a's


def test_a_b_rep_lid_gets_its_plane_but_never_an_out_of_the_fluid_normal(tmp_path):
    from meshpipeline.cad.alpha_wrap.inside_stage import with_normals
    lid = tmp_path / "inlet.stl"
    write_stl_binary(lid, [((0, 0, 0.1), (1, 0, 0.1), (0, 1, 0.1)), ((1, 0, 0.1), (1, 1, 0.1), (0, 1, 0.1))])
    t = {"openings": {"inlet": {"area": 1.0, "centroid": [0.5, 0.5, 0.1]}}, "stls": {"inlet": str(lid)}}
    got = with_normals(t)["openings"]["inlet"]
    assert "normal" not in got and abs(abs(got["plane_normal"][2]) - 1.0) < 1e-6


# ------------------------------------------------------------------ INT-tmp18/19/20: the inside wrap's refusals ----
def _box_stl(path: Path, lo, hi):
    write_stl_binary(path, [tuple(map(tuple, t)) for t in np.asarray(_box_triangles(lo, hi), float)])


def _fake_wall(names: list[str], record: dict | None = None):
    from meshpipeline.cad.alpha_wrap.inside import InsideWall, Opening
    T = np.asarray(_box_triangles((0, 0, 0), (10, 10, 40)), float)
    V, inv = np.unique(T.reshape(-1, 3), axis=0, return_inverse=True)
    F = inv.reshape(-1, 3)
    C = V[F].mean(axis=1)
    labels = np.zeros(len(F), np.int64)
    labels[np.isclose(C[:, 2], 0.0)] = 1
    labels[np.isclose(C[:, 2], 40.0)] = 2
    ops = [Opening(n, "inlet" if k == 0 else "outlet", np.array([5.0, 5.0, 0.0 if k == 0 else 40.0]), 5.0, 10.0,
                   100.0, np.array([0.0, 0.0, -1.0 if k == 0 else 1.0])) for k, n in enumerate(names)]
    rec = {"alpha_mm": 1.0, "offset_mm": 0.1, "distances": {}, **(record or {})}
    return InsideWall(V=V, F=F, labels=labels, openings=ops, interior=np.array([5.0, 5.0, 20.0]), record=rec)


def _wrap_ws(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    _box_stl(ws / "input.stl", (0, 0, 0), (0.01, 0.01, 0.04))
    patches = [{"name": "inlet", "type": "inlet", "diameter_mm": 8, "near_mm": [5, 5, 0]},
               {"name": "outlet_1", "type": "outlet", "diameter_mm": 8, "near_mm": [5, 5, 40]},
               {"name": "outlet_2", "type": "outlet", "diameter_mm": 8, "near_mm": [5, 0, 20]},
               {"name": "wall", "type": "wall"}]
    return ws, patches


def test_openings_the_wrap_cannot_reach_are_left_as_wall_and_the_rest_wrapped_once_more(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import inside as IW
    from meshpipeline.cad.alpha_wrap import inside_stage as IS
    from meshpipeline.cad.fluid_passages import openings_not_meshed
    from meshpipeline.cad.internal_surface import bound_patches
    ws, patches = _wrap_ws(tmp_path)
    calls = []

    def wrap(T, ops, workdir, *, log, seal_mm, closed, **kw):
        assert "timeout_s" not in kw                                   # INT-tmp48: the wrap holds no clock
        calls.append(([o.name for o in ops], [c.name for c in closed]))
        if len(calls) == 1:
            raise IW.InsideRefused("not_reached", "The wrap could not get into outlet_2 ...",
                                   {"refusal": {"names": ["outlet_2"]}}, users=True)
        return _fake_wall(["inlet", "outlet_1"])
    monkeypatch.setattr(IW, "wrap_inside", wrap)
    rec = IS.stage_by_inside_wrap(ws, ws / "_stls", intake_patches=patches, why="test")
    assert rec is not None and sorted(rec["openings"]) == ["inlet", "outlet_1"]
    assert calls[1][0] == ["inlet", "outlet_1"] and calls[1][1] == ["outlet_2"]      # closed like a marked hole
    told = openings_not_meshed(ws)
    assert list(told) == ["outlet_2"] and "left as wall" in told["outlet_2"]
    assert [p["name"] for p in bound_patches(ws, patches)] == ["inlet", "outlet_1", "wall"]
    rep = IS.read_report(ws)
    assert rep["built"] and "outlet_2" in rep["left_out"] and "left as wall" in rep["words"]


def test_a_wrap_that_cannot_keep_an_inlet_and_an_outlet_still_refuses(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import inside as IW
    from meshpipeline.cad.alpha_wrap import inside_stage as IS
    from meshpipeline.cad.internal_surface import InternalSurfaceError
    ws, patches = _wrap_ws(tmp_path)

    def wrap(T, ops, workdir, **kw):
        raise IW.InsideRefused("not_reached", "could not get into outlet_1 and outlet_2",
                               {"refusal": {"names": ["outlet_1", "outlet_2"]}}, users=True)
    monkeypatch.setattr(IW, "wrap_inside", wrap)
    with pytest.raises(InternalSurfaceError):
        IS.stage_by_inside_wrap(ws, ws / "_stls", intake_patches=patches, why="test")


def test_the_staging_holds_no_clock():
    # INT-tmp21 as amended by INT-tmp48: no staging deadline, no share of the job's time, no guard clock on the CAD
    # kernel's try - each runs while it progresses and gives way only on a stall or a crawl
    from meshpipeline.cad.alpha_wrap import inside_stage as S
    from meshpipeline.engines.bodyfit import internal as I
    for gone in ("plan_staging_clock", "fluid_guard_s", "plan_clock_s", "FLUID_GUARD_S", "FLUID_GUARD_FOLLOWED_S",
                 "FLUID_BUDGET_SHARE", "STAGING_BUDGET_SHARE"):
        assert not hasattr(I, gone), gone
    assert not hasattr(S, "clocked") and I.RULE_STAGING_CLOCK == "INT-tmp21" and I.FLUID_KIND == "cad_surface"


def test_a_stalled_cad_kernel_build_gives_way_in_the_watchs_words(tmp_path, monkeypatch):
    from meshpipeline.engines import progress_watch as PW
    from meshpipeline.engines import watched_step as WS
    from meshpipeline.engines.bodyfit import fluid_solid as FS
    from meshpipeline.engines.bodyfit import internal as I
    t = [0.0]
    w = PW.Watch(I.FLUID_KIND, clock=lambda: t[0], plain=I.FLUID_PLAIN)
    t[0] = 2 * PW.STAGE_KINDS[I.FLUID_KIND].window_s
    assert w.stuck() is not None

    def stopped(args, kind, **kw):
        assert kind == I.FLUID_KIND and "timeout" not in kw
        raise WS.StepStopped(args, w.record(stopped="process group"))
    monkeypatch.setattr(WS, "run_step", stopped)
    rec = I.build_fluid(tmp_path, {"cad": "x"})
    assert rec["ok"] is False and rec["code"] == "stalled" and rec["stopped"] == "stall"
    assert "built another way" in rec["words"] and rec["watch"]["words"] == rec["words"]
    assert json.loads((tmp_path / FS.RECORD_FILE).read_text())["code"] == "stalled"


def _big_plate_part(side_mm: float):
    # a 10 mm tube 100 mm long (its two mouths the openings) beside a thin plate side_mm square: the plate's area makes
    # the wall's face count, the tube's mouths the smallest opening
    tube = []
    a = np.linspace(0, 2 * np.pi, 33)
    for k in range(32):
        p0 = (5 * np.cos(a[k]), 5 * np.sin(a[k]))
        p1 = (5 * np.cos(a[k + 1]), 5 * np.sin(a[k + 1]))
        tube += [((p0[0], p0[1], 0), (p1[0], p1[1], 0), (p1[0], p1[1], 100)),
                 ((p0[0], p0[1], 0), (p1[0], p1[1], 100), (p0[0], p0[1], 100))]
    plate = np.asarray(_box_triangles((1000, 0, 0), (1000 + side_mm, side_mm, 1)), float)
    return np.concatenate([np.asarray(tube, float), plate])


@pytest.mark.parametrize("side,coarsened", [(5000.0, True), (8000.0, False)])
def test_a_part_too_big_for_the_wrap_is_wrapped_once_coarser_or_refused_past_half_its_opening(
        tmp_path, monkeypatch, side, coarsened):
    from meshpipeline.cad.alpha_wrap import inside as IW
    T = _big_plate_part(side)
    ops = IW.openings_of([{"name": "inlet", "type": "inlet", "diameter_mm": 10, "near_mm": [0, 0, 0]},
                          {"name": "outlet", "type": "outlet", "diameter_mm": 10, "near_mm": [0, 0, 100]}])

    def plane(loc, part_T, o, diag):
        o.normal = np.array([0.0, 0.0, -1.0 if o.centre[2] < 50 else 1.0])
        o.lid_radius = 1.5 * o.half
    monkeypatch.setattr(IW, "find_plane", plane)
    monkeypatch.setattr(IW, "place_seed", lambda sd, o, offset, *a, **k: o.centre - 2.0 * o.normal)
    ran = []

    def program(*a, **kw):
        ran.append(a[3])
        return {"ok": False, "why": "stopped in the test"}
    with pytest.raises(IW.InsideRefused) as err:
        IW.wrap_inside(T, ops, tmp_path / "w", program=program, log=lambda s: None)
    rec = json.loads((tmp_path / "w" / "inside_wrap_record.json").read_text())
    if coarsened:
        assert err.value.code == "program" and ran and rec["coarsened"]["rule"] == "INT-tmp20"
        assert 2.5 < rec["coarsened"]["alpha_mm"] <= 5.0 and ran[0] == pytest.approx(rec["coarsened"]["alpha_mm"], rel=1e-3)
    else:
        assert err.value.code == "too_big" and not ran


def test_a_far_wall_and_a_coarser_wrap_are_said_on_the_delivery():
    from meshpipeline.cad.alpha_wrap.words import inside_delivered_words
    w = inside_delivered_words({"far": {"p95_mm": 24.2, "limit_mm": 3.0, "max_mm": 40.0,
                                        "worst_at_mm": [548.9, -319.6, 220.5], "rule": "INT-tmp18"},
                                "coarsened": {"alpha_mm": 17.4, "from_mm": 4.4, "d_min_mm": 35.1}}, "test")
    assert "up to 24.2 mm" in w and "(548.9, -319.6, 220.5)" in w and "follows the wrap" in w
    assert "wrapped coarser than usual" in w and "35.1 mm" in w


def test_the_worst_spot_of_a_far_wall_is_where_it_lies_farthest_off_the_part():
    from meshpipeline.cad.alpha_wrap.inside import _worst_wall_spot
    from meshpipeline.cad.surface_wrap import SurfaceDistance
    part = np.asarray(_box_triangles((0, 0, 0), (10, 10, 10)), float)
    wall = np.asarray(_box_triangles((0, 0, 0), (10, 10, 13)), float)     # its top 3 mm off the part
    V, inv = np.unique(wall.reshape(-1, 3), axis=0, return_inverse=True)
    at = _worst_wall_spot(SurfaceDistance(part, 0.1), V, inv.reshape(-1, 3))
    assert at is not None and at[2] == pytest.approx(13.0, abs=0.01)


# ------------------------------------------------------------- INT-tmp16: spaces fed by nothing, left as wall ----
def _fed():
    from meshpipeline.engines.bodyfit.fluid_solid import fed_spaces, space_left_words
    return fed_spaces, space_left_words


def test_only_spaces_with_an_inlet_and_an_outlet_are_kept():
    fed_spaces, words = _fed()
    roles = {"inlet": "inlet", "outlet": "outlet", "outlet_2": "outlet"}
    assert fed_spaces([{"inlet", "outlet"}, {"outlet_2"}], roles) == ([0], [1])
    assert fed_spaces([{"inlet"}, {"outlet", "outlet_2"}], roles) == ([], [0, 1])
    w = words(["outlet_2"], [1.0, 2.0, 3.0])
    assert "at about (1.0, 2.0, 3.0) mm holds only outlet_2" in w and "not meshed" in w


def _staged_ws(tmp_path):
    ws = tmp_path / "ws"
    (ws / "_internal_stls").mkdir(parents=True)
    box = np.asarray(_box_triangles((0, 0, 0), (0.01, 0.01, 0.04)), float)
    C = box.mean(axis=1)
    parts = {"wall": box[~np.isclose(C[:, 2], 0.0) & ~np.isclose(C[:, 2], 0.04)],
             "inlet": box[np.isclose(C[:, 2], 0.0)], "outlet": box[np.isclose(C[:, 2], 0.04)][:1],
             "outlet_2": box[np.isclose(C[:, 2], 0.04)][1:]}
    stls = {}
    with open(ws / "fluid_boundary.stl", "w", encoding="utf-8") as fh:
        from meshpipeline.cad.stl_io import _write_solid
        for n, t in parts.items():
            p = ws / "_internal_stls" / f"{n}.stl"
            write_stl_binary(p, t)
            stls[n] = p.relative_to(ws).as_posix()
            _write_solid(fh, n, [tuple(map(tuple, x)) for x in t])
    rec = {"openings": {n: {"area": 5e-5, "centroid": [0.005, 0.005, 0.0 if n == "inlet" else 0.04]}
                        for n in ("inlet", "outlet", "outlet_2")},
           "roles": {"inlet": "inlet", "outlet": "outlet", "outlet_2": "outlet"}, "stls": stls, "wall_name": "wall",
           "interior_point": [0.005, 0.005, 0.02], "wall_bounds_fluid": True}
    return ws, rec


def test_openings_of_a_space_left_out_are_folded_into_the_wall_and_told_the_int_tmp9_way(tmp_path):
    from meshpipeline.cad.fluid_passages import openings_not_meshed
    from meshpipeline.engines.bodyfit.internal import STAGING_FACT, leave_out_openings
    from meshpipeline.engines.region_check import recorded_port_openings
    ws, rec = _staged_ws(tmp_path)
    state = {"intake_patches": [{"name": n, "type": r} for n, r in rec["roles"].items()]}
    out = leave_out_openings(ws, state, rec, {"outlet_2": "the space at about (5, 5, 40) mm holds only outlet_2"})
    assert sorted(out["openings"]) == ["inlet", "outlet"] and "outlet_2" not in out["stls"]
    solids = read_stl_solids(ws / "fluid_boundary.stl")
    assert "outlet_2" not in solids and len(solids["wall"]) == 8 + 1          # its lid joined the wall
    assert list(openings_not_meshed(ws)) == ["outlet_2"]
    assert "outlet_2" not in recorded_port_openings(ws)
    assert sorted(json.loads((ws / STAGING_FACT).read_text())["openings"]) == ["inlet", "outlet"]


# ---------------------------------------------------- INT-tmp15: the triangle wall before the wrap or the aside ----
def test_a_staged_wall_that_bounds_the_fluid_is_meshed_as_triangles(tmp_path, monkeypatch):
    from meshpipeline.engines.bodyfit import internal as I
    ws, rec = _staged_ws(tmp_path)
    monkeypatch.setattr(I, "stage", lambda *a, **kw: pytest.fail("restaged a wall that bounds the fluid"))
    got = I.triangle_wall_staging(ws, {}, rec)
    assert got is not None and got[0] is rec
    assert got[1]["ok"] and got[1]["triangle_wall"] and got[1]["fallback"] == "INT-tmp15"
    assert got[1]["volume_m3"] == pytest.approx(0.01 * 0.01 * 0.04, rel=1e-6)


def test_a_metal_skin_is_restaged_the_surface_way_and_nothing_staged_means_the_next_way(tmp_path, monkeypatch):
    from meshpipeline.engines.bodyfit import internal as I
    ws, rec = _staged_ws(tmp_path)
    _box_stl(ws / "input.stl", (0, 0, 0), (0.01, 0.01, 0.04))
    seen = []
    monkeypatch.setattr(I, "stage", lambda ws_, state, path: (seen.append(Path(path).name), rec)[1])
    got = I.triangle_wall_staging(ws, {}, {**rec, "wall_bounds_fluid": False})
    assert seen == ["input.stl"] and got is not None and got[1]["triangle_wall"]

    def refuse(*a, **kw):
        raise RuntimeError("the surface does not close")
    monkeypatch.setattr(I, "stage", refuse)
    assert I.triangle_wall_staging(ws, {}, None) is None
    monkeypatch.setattr(I, "stage", lambda *a, **kw: {**rec, "roles": {"inlet": "inlet"}})
    assert I.triangle_wall_staging(ws, {}, None) is None                       # no inlet and outlet left on it


def _stage_ws(tmp_path, monkeypatch, said):
    """A staged run for engines/bodyfit/internal.stage_fluid, the fluid found once a run for Opus: everything after
    the fluid is built (passages, the metal check, the region check) passes through, and what it keeps is caught."""
    from meshpipeline.engines.bodyfit import driver as D
    from meshpipeline.engines.bodyfit import internal as I
    from meshpipeline.engines.bodyfit import region_sanity as RS
    from meshpipeline.engines.bodyfit.staging import CAD_RECORD
    ws, rec = _staged_ws(tmp_path)
    (ws / CAD_RECORD).write_text("{}")
    kept = []

    async def tell(publish, text, op):
        said.append(op)
    monkeypatch.setattr(D, "_tell", tell)
    monkeypatch.setattr(I, "passages", lambda ws_, state, r, fluid: (r, fluid, "", []))
    monkeypatch.setattr(I, "seed_in_metal", lambda *a, **kw: None)
    monkeypatch.setattr(RS, "check", lambda *a, **kw: {"ok": True})
    monkeypatch.setattr(I, "keep_staged", lambda ws_, r, fluid, region, made: kept.append((r, fluid)))
    return ws, rec, I, kept


def _find(I, ws):
    return asyncio.run(I.stage_fluid(ws, {"intake_patches": []}, job_id="t", publish=None))


def test_a_staging_that_failed_stages_the_triangle_wall_before_stopping(tmp_path, monkeypatch):
    said = []
    ws, rec, I, kept = _stage_ws(tmp_path, monkeypatch, said)

    def boom(*a, **kw):
        raise RuntimeError("the B-rep could not be read")
    monkeypatch.setattr(I, "stage", boom)
    monkeypatch.setattr(I, "triangle_wall_staging", lambda ws_, state, r: None)
    got = _find(I, ws)
    assert not got["ok"] and got["why"] == "staging_failed" and got["words"].endswith("Nothing was meshed.")
    assert "standard mesher" not in got["words"]
    assert json.loads((ws / I.OUTCOME_FILE).read_text())["stepped_aside"] == "staging_failed"
    monkeypatch.setattr(I, "triangle_wall_staging", lambda ws_, state, r: (rec, {"ok": True, "triangle_wall": True}))
    monkeypatch.setattr(I, "build_fluid", lambda *a, **kw: pytest.fail("built a CAD fluid after the staging failed"))
    got = _find(I, ws)
    assert got["ok"] and got["fluid"]["triangle_wall"] and "bodyfit:triangle-wall" in said and kept


def test_a_fluid_the_cad_kernel_could_not_build_is_the_staged_wall_before_the_wrap(tmp_path, monkeypatch):
    said, guards, wrapped = [], [], []
    ws, rec, I, kept = _stage_ws(tmp_path, monkeypatch, said)
    monkeypatch.setattr(I, "stage", lambda *a, **kw: rec)
    monkeypatch.setattr(I, "fluid_job", lambda ws_, r: {"cad": "x"})
    monkeypatch.setattr(I, "build_fluid", lambda ws_, job, **kw: (guards.append(kw), {
        "ok": False, "code": "cap_failed", "problem": {"words": "the rim of outlet is not a closed loop"}})[1])
    monkeypatch.setattr(I, "_inside_wrap_staging", lambda *a, **kw: (wrapped.append(1), None)[1])
    monkeypatch.setattr(I, "triangle_wall_staging", lambda ws_, state, r: (r, {"ok": True, "triangle_wall": True}))
    got = _find(I, ws)
    assert guards == [{}] and not wrapped and "bodyfit:triangle-wall" in said      # INT-tmp48: no guard clock passed
    assert got["ok"] and got["fluid"]["cad_kernel"]["code"] == "cap_failed"
    # no triangle wall either: the wrap, then the stop with the kernel's own code
    monkeypatch.setattr(I, "triangle_wall_staging", lambda ws_, state, r: None)
    got = _find(I, ws)
    assert wrapped == [1] and not got["ok"] and got["why"] == "cap_failed"
    assert json.loads((ws / I.OUTCOME_FILE).read_text())["stepped_aside"] == "cap_failed"


def test_a_cad_fluid_with_a_space_left_out_tells_it_and_stages_the_rest(tmp_path, monkeypatch):
    from meshpipeline.cad.fluid_passages import openings_not_meshed
    said = []
    ws, rec, I, kept = _stage_ws(tmp_path, monkeypatch, said)
    monkeypatch.setattr(I, "stage", lambda *a, **kw: rec)
    monkeypatch.setattr(I, "fluid_job", lambda ws_, r: {"cad": "x"})
    monkeypatch.setattr(I, "build_fluid", lambda ws_, job: {
        "ok": True, "interior_point": [0.005, 0.005, 0.01],
        "spaces_left_out": [{"openings": ["outlet_2"], "words": "the space at about (5, 5, 40) mm holds only outlet_2"}]})
    got = _find(I, ws)
    assert got["ok"] and "bodyfit:space-left-out" in said and list(openings_not_meshed(ws)) == ["outlet_2"]
    assert sorted(got["rec"]["openings"]) == ["inlet", "outlet"] and got["rec"]["interior_point"] == [0.005, 0.005, 0.01]


# ------------------------------------------------------------------ INT-tmp17: local fixes on the mesh side ----
def _closed_boxes(*boxes):
    V, F = [], []
    for lo, hi in boxes:
        t = np.asarray(_box_triangles(lo, hi), float).reshape(-1, 3)
        u, inv = np.unique(t.round(9), axis=0, return_inverse=True)
        F.append(inv.reshape(-1, 3) + sum(len(v) for v in V))
        V.append(u)
    return np.vstack(V), np.vstack(F)


def test_small_closed_pieces_with_no_opening_are_dropped_and_told():
    from meshpipeline.engines.bodyfit.internal_mesh import drop_small_pieces
    V, F = _closed_boxes(((0, 0, 0), (100, 10, 10)), ((200, 0, 0), (201, 1, 1)))
    L = np.zeros(len(F), np.int64)
    C = V[F].mean(axis=1)
    L[np.isclose(C[:, 0], 0.0)] = 1
    L[np.isclose(C[:, 0], 100.0)] = 2
    got = drop_small_pieces(V, F, L)
    assert got is not None
    V2, F2, L2, said = got
    assert len(F2) == 12 and sorted(set(L2.tolist())) == [0, 1, 2] and said["pieces"] == 1
    assert "left out of the mesh" in said["words"] and said["rule"] == "INT-tmp17"
    # a small piece holding an opening, or a big one, stays (the gate then says what is wrong)
    L3 = L.copy()
    L3[C[:, 0] > 150] = 2
    assert drop_small_pieces(V, F, L3) is None
    V4, F4 = _closed_boxes(((0, 0, 0), (100, 10, 10)), ((200, 0, 0), (250, 10, 10)))
    assert drop_small_pieces(V4, F4, np.zeros(len(F4), np.int64)) is None


def test_route_ib_keeps_its_fill_when_the_layers_cannot_be_added(tmp_path):
    from meshpipeline.engines.bodyfit import internal_run as IR
    from meshpipeline.engines.bodyfit import runner as R
    ws = tmp_path
    fill = ws / R.KEEP_DIR / "polyMesh.iB_fill"
    fill.mkdir(parents=True)
    for f in R._POLYMESH:
        (fill / f).write_text("x")
    (ws / "constant" / "polyMesh").mkdir(parents=True)
    (ws / "constant" / "polyMesh" / "points").write_text("half-written")
    entry = {"route": "iB", "why": "snappyHexMesh (layers) rc 1"}
    assert IR.keep_fill(ws, fill, entry)
    assert (ws / "constant" / "polyMesh" / "points").read_text() == "x" and not fill.exists()
    assert entry["layers_failed"] and "kept without its layers" in entry["why"]
    assert not IR.keep_fill(ws, ws / "nothing", {"why": "x"})


def test_a_space_that_gives_no_mesh_is_told_and_the_others_delivered(tmp_path, monkeypatch):
    from meshpipeline.engines import passage as PA
    from meshpipeline.engines.bodyfit import internal_run as IR
    from meshpipeline.engines.bodyfit import runner as R
    spaces = [{"stl": "a.stl", "openings": ["inlet", "outlet"], "volume_m3": 1e-6},
              {"stl": "b.stl", "openings": ["inlet_1", "outlet_1"], "volume_m3": 1e-6}]
    for s in spaces:
        (tmp_path / s["stl"]).write_text("solid x\nendsolid x\n")
    spec = {"wall_name": "wall", "ports": [], "spaces": spaces, "layers": 0}

    def one(sub, sub_spec, **kw):
        if "inlet_1" in [p.get("name") for p in sub_spec.get("ports") or []] or sub.name == "s2":
            return {"rc": 1, "bodyfit": {"surface": {"ok": False, "why": "the wall could not be meshed"}}}
        (sub / "constant" / "polyMesh").mkdir(parents=True, exist_ok=True)
        (sub / "constant" / "polyMesh" / "owner").write_text("x")
        return {"rc": 0, "bodyfit": {"pick": {"route": "iP"}, "built": {"cells": 10}}}
    monkeypatch.setattr(IR, "_run_one", one)
    monkeypatch.setattr(R, "_write_system", lambda ws: None)
    monkeypatch.setattr(R, "_check", lambda ws, **kw: {"mesh_ok": True, "cells": 10})
    monkeypatch.setattr(R, "_census", lambda *a, **kw: {})
    monkeypatch.setattr(R, "export_volume_vtk", lambda *a, **kw: None)
    monkeypatch.setattr(PA, "passage_of_polymesh", lambda *a, **kw: {})
    out = IR.run_spaces(tmp_path, spec, spaces, bashrc="/dev/null")
    assert out["rc"] == 0
    (gone,) = out["bodyfit"]["spaces_not_meshed"]
    assert gone["openings"] == ["inlet_1", "outlet_1"] and "could not be meshed" in gone["words"]
    assert "1 more gave no mesh" in out["bodyfit"]["pick"]["why"]
    # nothing meshed: the run ends on it, as before
    import shutil
    shutil.rmtree(tmp_path / IR.SPACES_DIR, ignore_errors=True)
    monkeypatch.setattr(IR, "_run_one", lambda sub, sub_spec, **kw: {"rc": 1, "bodyfit": {}})
    assert IR.run_spaces(tmp_path, spec, spaces, bashrc="/dev/null")["rc"] != 0


def test_a_builds_local_fixes_are_told_to_opus_and_the_spaces_left_out_recorded(tmp_path):
    from meshpipeline.cad.fluid_passages import openings_not_meshed
    from meshpipeline.engineer.routes.hexcore_internal import local_fixes
    (tmp_path / "case").mkdir()
    rep = {"surface": {"pieces_dropped": {"words": "1 small closed piece ... left out of the mesh"}},
           "spaces_not_meshed": [{"openings": ["inlet_1", "outlet_1"],
                                  "words": "the separate space with inlet_1, outlet_1 could not be meshed"}]}
    (tmp_path / "native.json").write_text(json.dumps({"rc": 0, "bodyfit": rep}))
    lines = local_fixes(tmp_path)
    assert lines == ["1 small closed piece ... left out of the mesh",
                     "the separate space with inlet_1, outlet_1 could not be meshed"]
    assert sorted(openings_not_meshed(tmp_path / "case")) == ["inlet_1", "outlet_1"]
    assert local_fixes(tmp_path / "nothing") == []
