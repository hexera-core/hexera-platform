"""INT-tmp33 .. INT-tmp35: more of the hex core's internal run-ending stops made LOCAL, on synthetic inputs only (the
heavy steps - the wrap program, gmsh, the mesher - faked or not reached). INT-tmp32 is in test_bodyfit_leak_close."""
from __future__ import annotations

import json
import time

import pytest


# ------------------------------------------------------------- INT-tmp33: a wrap started late is not starved ----
def test_a_wrap_started_past_the_stagings_share_takes_half_the_jobs_time_left(tmp_path):
    from meshpipeline.cad.alpha_wrap.inside_stage import CLOCK_MIN_S, LATE_WRAP_SHARE, RULE_LATE_WRAP, clocked
    from meshpipeline.engines.bodyfit.internal import plan_staging_clock
    assert RULE_LATE_WRAP == "INT-tmp33"
    now = time.time()
    plan_staging_clock(tmp_path, 1600.0, now=now - 720.0)      # 12 minutes ago: the share (800 s) ran out 80 s ago
    got = clocked(tmp_path, 1800.0, now=now)
    assert got == pytest.approx(LATE_WRAP_SHARE * (1600.0 - 720.0), abs=1.0) and got > CLOCK_MIN_S
    # 20 s into the staging: half the job's time left (790 s), never less than the share's own 780 s; past the job's
    # own end, the floor as before
    assert clocked(tmp_path, 1800.0, now=now - 700.0) == pytest.approx(790.0, abs=1.0)
    assert clocked(tmp_path, 1800.0, now=now + 2000.0) == CLOCK_MIN_S
    assert clocked(tmp_path, 300.0, now=now) == 300.0                     # never past the wrap's own time


def test_a_deadline_written_before_the_job_deadline_was_kept_reads_as_before(tmp_path):
    from meshpipeline.cad.alpha_wrap.inside_stage import CLOCK_FILE, CLOCK_MIN_S, clocked
    (tmp_path / CLOCK_FILE).write_text(json.dumps({"until_epoch": time.time() - 60.0}))
    assert clocked(tmp_path, 1800.0) == CLOCK_MIN_S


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
def test_a_route_whose_measured_time_fits_starts_under_the_floor():
    from meshpipeline.engines.bodyfit import runner as R
    from meshpipeline.engines.bodyfit.internal_run import LADDER_MARGIN, RULE_SHORT_TIME, route_starts
    assert RULE_SHORT_TIME == "INT-tmp35"
    assert route_starts(13.0, 4.2, False)                          # 13 s left, iB expected 4 s
    assert not route_starts(13.0, 13.0 / LADDER_MARGIN + 1.0, False)
    assert not route_starts(13.0, 0.0, False)                      # nothing measured: the floor stands
    assert route_starts(R.B_MIN_SECONDS, 0.0, False)
    assert not route_starts(60.0, 4.2, True)                       # with a sound mesh: as before (the floor too)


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


@pytest.mark.parametrize("probe_s,started", [(4.0, True), (60.0, False)])
def test_with_little_time_left_the_measured_route_runs_and_meshes(tmp_path, monkeypatch, probe_s, started):
    IR, ran = _fake_routes(monkeypatch, probe_s)
    spec = {"time_budget_s": 40.0, "layers": 2, "wall_name": "wall"}            # 35% of 40 s: 14 s for the routes
    out = IR._run_one(tmp_path, spec, timeout=600.0, bashrc="/dev/null", finish=False)
    assert ran == (["iB"] if started else [])
    rec = out["bodyfit"]
    assert (rec.get("built") or {}).get("route") == ("iB" if started else None)
    if not started:
        assert any(r.get("route") == "iB" and "not started" in str(r.get("why")) for r in rec["routes"])


def test_with_the_hex_core_named_the_first_share_is_not_kept_for_another_mesher(tmp_path, monkeypatch):
    from meshpipeline.engines.bodyfit import runner as R
    from meshpipeline.engines.bodyfit.internal_run import ROUTES_SHARE_ALL
    IR, _ran = _fake_routes(monkeypatch, 4.0)
    out = IR._run_one(tmp_path, {"time_budget_s": 40.0, "layers": 2, "wall_name": "wall", "routes_alone": True},
                      timeout=600.0, bashrc="/dev/null", finish=False)
    clock = out["bodyfit"]["clock"]
    assert clock["share"] == ROUTES_SHARE_ALL and clock["alone"] == "INT-tmp35"
    out2 = IR._run_one(tmp_path, {"time_budget_s": 40.0, "layers": 2, "wall_name": "wall"},
                       timeout=600.0, bashrc="/dev/null", finish=False)
    assert out2["bodyfit"]["clock"]["share"] == R.ROUTES_SHARE and "alone" not in out2["bodyfit"]["clock"]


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
    monkeypatch.setattr(I, "build_fluid", lambda ws_, job, guard_s=None: {"ok": False, "code": "cap_failed"})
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
