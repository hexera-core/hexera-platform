"""INT-tmp33 .. INT-tmp35: more of the hex core's internal run-ending stops made LOCAL, on synthetic inputs only (the
heavy steps - the wrap program, gmsh, the mesher - faked or not reached). INT-tmp32 is in test_bodyfit_leak_close."""
from __future__ import annotations

import json

import pytest


# ------------------------------------------------------------- INT-tmp33: a wrap started late is not starved ----
def test_a_wrap_started_late_holds_no_clock_at_all():
    # INT-tmp33 as amended by INT-tmp48: the wrap is never cut to a staging deadline or a share of the job's time -
    # its programs run while they progress (watched), whenever the wrap started
    import inspect

    from meshpipeline.cad.alpha_wrap import inside as IW
    from meshpipeline.cad.alpha_wrap import inside_stage as S
    assert S.RULE_LATE_WRAP == "INT-tmp33"
    for gone in ("clocked", "CLOCK_FILE", "CLOCK_MIN_S", "LATE_WRAP_SHARE", "STAGE_SECONDS"):
        assert not hasattr(S, gone), gone
    assert "timeout_s" not in inspect.signature(S.stage_by_inside_wrap).parameters
    assert "timeout_s" not in inspect.signature(IW.wrap_inside).parameters
    assert "timeout" not in inspect.signature(IW.run_inside_program).parameters


def test_a_stalled_wrap_program_comes_back_stalled_with_the_watchs_words(tmp_path, monkeypatch):
    # #38: the wrap program stopped by its watch (never a clock) comes back {"ok": False, "stalled": True}: in
    # wrap_inside a FINER wrap that does so keeps the coarser one already built; a first wrap is refused in these words
    from meshpipeline.cad.alpha_wrap import inside as IW
    from meshpipeline.cad.alpha_wrap import words as W
    from meshpipeline.engines import progress_watch as PW
    from meshpipeline.engines import watched_step as WS
    t = [0.0]
    w = PW.Watch("wrap", clock=lambda: t[0], plain="wrapping of the part")
    t[0] = 2 * PW.STAGE_KINDS["wrap"].window_s
    assert w.stuck() is not None

    def stopped(args, kind, **kw):
        assert kind == "wrap" and "timeout" not in kw
        raise WS.StepStopped(args, w.record(stopped="process group"))
    monkeypatch.setattr(WS, "run_captured", stopped)
    from meshpipeline.cad.alpha_wrap import watched as WA
    from meshpipeline.cad.alpha_wrap import wrap as WR
    monkeypatch.setattr(WR, "WATCHED", [False])        # the run_captured runner (the wall line's is below)
    r = IW.run_inside_program(tmp_path / "s.stl", tmp_path / "s.xyz", tmp_path / "o.stl", 1.0, 0.1, exe="wrapper")
    assert r["ok"] is False and r["stalled"] and r["watch"]["words"] == r["why"]
    assert "given up" in r["why"] and "minutes" in r["why"]
    assert W.inside_refused_words("stalled", words=r["why"]) == r["why"]
    # joined3: the wall line's watched runner (WATCH-1, on by default) comes back stalled too, in the watch's words
    monkeypatch.setattr(WR, "WATCHED", [True])

    class _Out:
        stopped, returncode = True, -15
        record = w.record(stopped="process group")
    monkeypatch.setattr(WA, "wrap_kind", lambda exe: ("wrap", None, None))
    monkeypatch.setattr(WA, "run_child", lambda *a, **k: _Out())
    r2 = IW.run_inside_program(tmp_path / "s.stl", tmp_path / "s.xyz", tmp_path / "o.stl", 1.0, 0.1, exe="wrapper")
    assert r2["ok"] is False and r2["stalled"] and r2["why"] and r2["watch"]["words"] == r2["why"]


# ------------------------------------------------------- INT-tmp34: one face, one opening on a fluid domain ----
def test_a_ring_and_the_disc_it_rims_go_one_to_each_opening():
    from meshpipeline.engines.bodyfit.fluid_solid import RULE_ONE_CLAIM, face_owners
    assert RULE_ONE_CLAIM == "INT-tmp34"
    ring, disc = 0.0478, 0.00203                                     # m2: a 247 mm ring round a 51 mm disc
    areas = {"outlet_1": ring, "outlet_2": disc, "inlet": 0.073}
    both = ["outlet_1", "outlet_2"]
    assert face_owners([ring, disc], [both, both], areas) == ["outlet_1", "outlet_2"]
    assert face_owners([disc, ring], [both, both], areas) == ["outlet_2", "outlet_1"]
    # an opening that is the whole end (ring and disc) and one that is the disc: the disc to the disc's, the ring on
    assert face_owners([ring, disc], [both, both], {"outlet_1": ring + disc, "outlet_2": disc}) == both
    # a face one lid takes stays that opening's; no areas known: still one face each
    assert face_owners([0.073], [["inlet"]], areas) == ["inlet"]
    assert sorted(face_owners([ring, disc], [both, both], {})) == both


def test_an_opening_left_with_no_face_takes_back_the_face_that_matches_it():
    from meshpipeline.engines.bodyfit.fluid_solid import face_owners
    # both faces read nearer outlet_1's area: outlet_2 still gets the one of its claim nearest its own
    both = ["outlet_1", "outlet_2"]
    got = face_owners([0.03, 0.02], [both, both], {"outlet_1": 0.05, "outlet_2": 0.001})
    assert sorted(got) == ["outlet_1", "outlet_2"] and got[1] == "outlet_2"
    # one face two lids take: one opening keeps it, the other is left with none (the stop says so, as before)
    assert face_owners([0.03], [both], {"outlet_1": 0.03, "outlet_2": 0.03}) == ["outlet_1"]


def test_the_meshs_surface_step_tells_faces_with_one_centre_apart_by_area():
    import numpy as np

    from meshpipeline.engines.bodyfit.internal_mesh import MM, cap_of_face
    c = [0.0, 0.0, 0.3048]
    caps = [{"name": "outlet_1", "face_centroids": [c], "face_areas": [0.0478]},
            {"name": "outlet_2", "face_centroids": [[1e-18, 0.0, 0.3048]], "face_areas": [0.00203]}]
    at = MM * np.asarray(c)
    assert cap_of_face(at, lambda: 0.0478 * MM * MM, caps, 0.05) == "outlet_1"
    assert cap_of_face(at, lambda: 0.00203 * MM * MM, caps, 0.05) == "outlet_2"
    assert cap_of_face(at + 10.0, lambda: 0.0478 * MM * MM, caps, 0.05) is None          # the wall
    # a record written before the areas were kept: the nearest centre, as before
    old = [{"name": "a", "face_centroids": [c]}, {"name": "b", "face_centroids": [[0.001, 0.0, 0.3048]]}]
    assert cap_of_face(at, lambda: pytest.fail("area read with none recorded"), old, 2.0) == "a"


# ---------------------------------------------------------------- INT-tmp35: a short clock still meshes ----
def test_no_route_waits_on_a_floor():
    # INT-tmp35 as amended by INT-tmp48: no floor, no slice - the order is the plan's, from counts
    from meshpipeline.engines.bodyfit import runner as R
    from meshpipeline.engines.bodyfit.internal_run import RULE_SHORT_TIME, ladder_order
    assert RULE_SHORT_TIME == "INT-tmp35"
    assert not hasattr(R, "B_MIN_SECONDS") and not hasattr(R, "ROUTES_SHARE") and not hasattr(R, "PROBE_SECONDS")
    assert ladder_order({"layers": 2}) == ("iP", "iP1", "iB", "iA")


def _fake_routes(monkeypatch, probe_s: float):
    from meshpipeline.engines.bodyfit import internal_run as IR
    from meshpipeline.engines.bodyfit import plan as P
    from meshpipeline.engines.bodyfit import runner as R
    ran: list[str] = []
    monkeypatch.setattr(R, "_write_system", lambda ws: None)
    monkeypatch.setattr(R, "_keep", lambda ws, route: None)
    monkeypatch.setattr(R, "_restore", lambda ws, route: None)
    monkeypatch.setattr(IR, "_stage", lambda ws, stage, **kw: (0, {"ok": True, "seconds": 0.1}))
    monkeypatch.setattr(IR, "gate_changed_wall", lambda surf: False)
    monkeypatch.setattr(IR, "cubes_inside", lambda *a, **kw: None)
    monkeypatch.setattr(IR, "cubes_settle", lambda *a, **kw: None)
    monkeypatch.setattr(IR, "fill_probe", lambda ws, **kw: {"hxt": True, "seconds": probe_s})

    def route(ws, name, spec, **kw):
        ran.append(name)
        return {"route": name, "mesh_ok": True, "fatal": [], "quality": {"cells": 10}}
    monkeypatch.setattr(IR, "_route", route)
    monkeypatch.setattr(P, "clean", lambda r: False)
    monkeypatch.setattr(P, "pick", lambda a, b, c, p: ("B", "the fill") if b else (None, "none"))
    return IR, ran


@pytest.mark.parametrize("probe_s", [4.0, 60.0])
def test_with_little_time_left_the_planned_route_runs_and_meshes(tmp_path, monkeypatch, probe_s):
    # INT-tmp43 / 48: whatever the probe measured, iP and then iB are tried for their counted reasons
    IR, ran = _fake_routes(monkeypatch, probe_s)
    spec = {"layers": 2, "wall_name": "wall"}
    out = IR._run_one(tmp_path, spec, bashrc="/dev/null", finish=False)
    assert ran[:2] == ["iP", "iB"]
    assert (out["bodyfit"].get("built") or {}).get("route") == "iB"


def test_the_hex_core_named_or_not_runs_the_same_ladder(tmp_path, monkeypatch):
    # INT-tmp35 / 48: no share of a clock is kept for another mesher either way - the same planned routes run
    IR, ran = _fake_routes(monkeypatch, 4.0)
    out = IR._run_one(tmp_path, {"layers": 2, "wall_name": "wall", "routes_alone": True}, bashrc="/dev/null",
                      finish=False)
    first = list(ran)
    ran.clear()
    out2 = IR._run_one(tmp_path, {"layers": 2, "wall_name": "wall"}, bashrc="/dev/null", finish=False)
    assert ran == first and out["bodyfit"]["ladder"]["order"] == out2["bodyfit"]["ladder"]["order"]
    assert "clock" not in out["bodyfit"]


# ----------------------------------------- INT-tmp36: a triangle wall whose passages refuse tries the inside wrap ----
class _Run:
    async def fence(self, _what):
        return None

    def outcome(self, **kw):
        return type("O", (), {"produced_deliverable": False, "terminal_value": kw.get("failure_marker")})()

    def note_native_run(self, **kw):
        return None


def _drive_after_triangle_wall(tmp_path, monkeypatch, *, wrap_settles: bool):
    import asyncio

    import numpy as np

    from meshpipeline.cad.stl_io import _box_triangles, write_stl_binary
    from meshpipeline.engines.bodyfit import driver as D
    from meshpipeline.engines.bodyfit import internal as I
    from meshpipeline.engines.bodyfit import triangle_wall as TW
    from meshpipeline.engines.bodyfit.staging import CAD_RECORD
    ws = tmp_path / "ws"
    (ws / "_internal_stls").mkdir(parents=True)
    write_stl_binary(ws / "input.stl", [tuple(map(tuple, t)) for t in np.asarray(_box_triangles((0, 0, 0), (1, 1, 1)))])
    (ws / CAD_RECORD).write_text("{}")
    rec = {"openings": {"inlet": {}, "outlet": {}}, "roles": {"inlet": "inlet", "outlet": "outlet"}, "stls": {}}
    said, wrapped = [], []

    async def tell(publish, text, op):
        said.append(op)
    monkeypatch.setattr(D, "_tell", tell)
    monkeypatch.setattr(I, "stage", lambda *a, **kw: rec)
    monkeypatch.setattr(I, "fluid_job", lambda ws_, r: {"cad": "x"})
    monkeypatch.setattr(I, "build_fluid", lambda ws_, job: {"ok": False, "code": "cap_failed"})
    monkeypatch.setattr(I, "triangle_wall_staging", lambda ws_, state, r: (r, {"ok": True, "triangle_wall": True}))

    def wrap(ws_, state, why):
        wrapped.append(why)
        (ws_ / "inside_wrap_report.json").write_text(json.dumps({"built": wrap_settles}))
        return {**rec, "source": "inside_wrap"} if wrap_settles else None
    monkeypatch.setattr(I, "_inside_wrap_staging", wrap)
    lone = "a confirmed opening opens into nothing the mesh can fill: 'inlet': its lid stands on its own"
    monkeypatch.setattr(TW, "split_passages", lambda ws_, rec_, patches: {
        "rec": rec_, "refusal": "" if rec_.get("source") == "inside_wrap" else lone})
    monkeypatch.setattr(I, "plan_case", lambda *a, **kw: None)          # the run ends at the plan: "no_field"
    out = asyncio.run(I.drive(ws, {"intake_patches": []}, job_id="t", publish=None,  # type: ignore[arg-type]
                              run=_Run()))  # type: ignore[arg-type]
    return I, ws, out, said, wrapped


def test_a_triangle_walls_opening_into_nothing_is_settled_by_the_inside_wrap(tmp_path, monkeypatch):
    I, ws, out, said, wrapped = _drive_after_triangle_wall(tmp_path, monkeypatch, wrap_settles=True)
    assert wrapped == [I.WRAP_AFTER_PASSAGES_WHY] and I.RULE_WRAP_AFTER_PASSAGES == "INT-tmp36"
    assert "bodyfit:inside-wrap" in said and "bodyfit:passages" not in said
    assert json.loads((ws / I.OUTCOME_FILE).read_text())["stepped_aside"] == "no_field"     # on to the plan


def test_when_the_wrap_does_not_settle_it_the_passage_refusal_stands(tmp_path, monkeypatch):
    I, ws, out, said, wrapped = _drive_after_triangle_wall(tmp_path, monkeypatch, wrap_settles=False)
    assert len(wrapped) == 1 and "bodyfit:passages" in said and out[1] == I.STAGING_REFUSED


def test_the_driver_says_whether_another_mesher_may_follow(monkeypatch):
    from meshpipeline.engines.bodyfit.internal import engine_named
    from meshpipeline.pipeline import engine_fallback as EF
    monkeypatch.setattr(EF, "may_switch_on_its_own", lambda state: not state.get("pinned"))
    assert engine_named({"pinned": True}) and not engine_named({})
