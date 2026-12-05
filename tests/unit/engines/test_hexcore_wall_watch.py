# Responsibility: WATCH-1 in the hex core wall stage - every step of the wall runs until it is done or the progress
# watch finds it stuck; no clock ends, refuses or coarsens a step that still makes progress.
"""The wall stage under the progress watch (cad/alpha_wrap/watched.py and its users)."""
from __future__ import annotations

import stat
import time

import numpy as np
import pytest


def _exe(tmp_path, name: str, lines: list[str]):
    p = tmp_path / name
    p.write_text("\n".join(["#!/bin/sh", *lines]) + "\n")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


def _box(n: int = 6, size: float = 10.0) -> tuple[np.ndarray, np.ndarray]:
    """A closed, outward box surface of 6 x 2 n^2 triangles (welded)."""
    from meshpipeline.cad.alpha_wrap import mesh_ops as O
    g = np.linspace(0.0, size, n + 1)
    T: list = []
    for ax in range(3):
        u, v = [a for a in range(3) if a != ax]
        for side in (0.0, size):
            for i in range(n):
                for j in range(n):
                    q = []
                    for di, dj in ((0, 0), (1, 0), (1, 1), (0, 1)):
                        p = np.zeros(3)
                        p[ax], p[u], p[v] = side, g[i + di], g[j + dj]
                        q.append(p)
                    T += [[q[0], q[1], q[2]], [q[0], q[2], q[3]]]
    V, F = O.weld(np.asarray(T, float), tol=1e-9)
    # every face outward: the box's centre on each face's inner side
    c = V[F].mean(axis=1)
    nrm = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    flip = np.einsum("ij,ij->i", nrm, c - 0.5 * size) < 0
    F[flip] = F[flip][:, [0, 2, 1]]
    return V, F


def _short(monkeypatch, kind: str, window: float = 1.0):
    """The stage kind's window made short for a test (the table itself is not changed)."""
    from meshpipeline.engines import progress_watch as PW
    k = PW.STAGE_KINDS[kind]
    monkeypatch.setitem(PW.STAGE_KINDS, kind, PW.StageKind(k.name, window, k.plain, k.slowest_rate, "test"))


def test_a_wrap_program_that_prints_its_progress_gets_the_short_window_an_older_one_the_long(tmp_path):
    from meshpipeline.cad.alpha_wrap import watched as WA
    new = _exe(tmp_path, "aw3", ['echo "hexera-alphawrap 3 (CGAL 5.6.3, progress lines)"'])
    old = _exe(tmp_path, "aw2", ['echo "hexera-alphawrap 2 (CGAL 5.6.3)"'])
    assert WA.wrap_kind(new) == ("wrap_fine", WA.WRAP_COUNTER, "gates")
    assert WA.wrap_kind(old) == ("wrap", None, None)
    from meshpipeline.engines import progress_watch as PW
    for kind in ("wrap_fine", "remesh", "wall"):
        assert kind in PW.STAGE_KINDS and PW.STAGE_KINDS[kind].plain


def test_a_child_that_keeps_printing_progress_runs_past_its_window_and_a_silent_one_is_stopped(tmp_path, monkeypatch):
    """A program giving a new count every half second runs on past the (1 s) window to its end; one that prints
    nothing and does nothing is stopped at the window - its whole group - and the sentence says so."""
    from meshpipeline.cad.alpha_wrap import watched as WA
    _short(monkeypatch, "wrap_fine", 1.5)
    busy = _exe(tmp_path, "busy", ["for i in 1 2 3 4 5 6; do echo \"[aw] gates $i\"; sleep 0.5; done", "echo done"])
    t0 = time.monotonic()
    got = WA.run_child([busy], "wrap_fine", log_path=tmp_path / "b.log", counters=WA.WRAP_COUNTER,
                       total_counter="gates", poll_s=0.2)
    assert not got.stopped and got.returncode == 0 and time.monotonic() - t0 >= 2.5
    stuck = _exe(tmp_path, "stuck", ["echo start", "sleep 60"])
    t0 = time.monotonic()
    got = WA.run_child([stuck], "wrap_fine", log_path=tmp_path / "s.log", poll_s=0.2, plain="wrap at 1 mm")
    assert got.stopped and time.monotonic() - t0 < 20
    facts = got.record.facts(then="so the next coarser wrap size was used")
    assert facts["verdict"] == "stalled"
    assert facts["words"].startswith("The wrap at 1 mm made no progress for")
    assert WA.QUIET.get("wrap_fine", 0.0) >= 1.0


def test_an_in_process_loop_is_judged_before_its_tick_and_is_off_when_not_watched(monkeypatch):
    from meshpipeline.cad.alpha_wrap import watched as WA
    from meshpipeline.cad.alpha_wrap import wrap as WR
    from meshpipeline.engines import progress_watch as PW
    now = [0.0]
    loop = WA.Loop("the gate")
    loop.w = PW.Watch("wall", clock=lambda: now[0], window_s=10.0, plain="clean-up of the wall")
    now[0] = 5.0
    assert not loop.tick()            # a round of 5 s: moving
    now[0] = 30.0
    assert loop.tick()                # the round since took 25 s, past the 10 s window: stuck
    f = loop.facts(then="so the wall was judged as it was")
    assert f["verdict"] == "stalled" and "clean-up of the wall made no progress" in f["words"]
    monkeypatch.setattr(WR, "WATCHED", [False])
    off = WA.Loop("the gate")
    assert off.w is None and not off.tick() and off.facts("x") is None


def test_the_gate_reads_no_clock_under_the_watch(monkeypatch):
    """Given no seconds at all, the gate still makes all its counted moves (no clock ends it) and is not timed out."""
    from meshpipeline.cad.alpha_wrap import gate as G
    from meshpipeline.cad.alpha_wrap import mesh_ops as O
    V, F = _box(n=6)
    f = 0
    a, b, c = F[f]
    p = V[a] + 0.01 * (V[b] - V[a]) + 1e-4 * (V[c] - V[a])
    V2 = np.vstack([V, p])
    m = len(V)
    nb = np.flatnonzero(np.isin(F[:, 0], [a, b]) & np.isin(F[:, 1], [a, b]) |
                        np.isin(F[:, 1], [a, b]) & np.isin(F[:, 2], [a, b]) |
                        np.isin(F[:, 2], [a, b]) & np.isin(F[:, 0], [a, b]))
    g = [x for x in nb.tolist() if x != f][0]
    d = [x for x in F[g].tolist() if x not in (a, b)][0]
    F2 = np.vstack([np.delete(F, [f, g], axis=0), [[a, m, c], [m, b, c], [b, m, d], [m, a, d]]])
    if O.volumes(V2, F2).sum() < 0:
        F2 = F2[:, [0, 2, 1]]
    W, WF, rec = G.gate(V2, F2, tol=0.05, seconds=0.0)
    assert rec["checks"]["passes"] and rec["checks"]["slivers"] == 0
    assert not rec["timed_out"] and "watch" not in rec


def test_the_remesher_runs_with_its_passes_printed_and_a_stuck_one_fails_alone(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import remesh as RM
    from meshpipeline.cad.alpha_wrap import wrap as WR
    _short(monkeypatch, "remesh", 1.5)
    ok = _exe(tmp_path, "mm", ['echo "args $*"'])
    assert RM.run_mmgs([ok, "-in", "a", "-v", "1"], tmp_path, "m.log", timeout=-5.0) == 0
    assert "-v 5" in (tmp_path / "m.log").read_text()          # (output only: the passes printed)
    hang = _exe(tmp_path, "hang", ["echo start", "sleep 60"])
    with pytest.raises(RM.Stuck) as ei:
        RM.run_mmgs([hang, "-v", "1"], tmp_path, "h.log", timeout=1e9)
    assert ei.value.watch["verdict"] == "stalled" and "re-meshing of the wall" in str(ei.value)
    monkeypatch.setattr(WR, "WATCHED", [False])
    with pytest.raises(RM.ClockStop):
        RM.run_mmgs([hang, "-v", "1"], tmp_path, "h2.log", timeout=0.5)


def test_every_watch_stop_of_the_wall_is_said_once_in_order():
    from meshpipeline.cad.alpha_wrap import stage as ST
    s1 = "The wrap at 1 mm made no progress for 31 minutes, so the next coarser wrap size was used."
    s2 = "The clean-up of the wall made no progress for 6 minutes, so the wall was judged as it was."
    rec = {"watch_words": [s1], "wrap": {"steps": [{"watch": {"verdict": "stalled", "words": s1}}]},
           "gate": {"watch": {"verdict": "stalled", "words": s2}}, "remesh": {"second_pass_failed": {}},
           "watch_stops": [{"verdict": "crawling", "words": s2}]}
    ST._said_watch(rec)
    assert rec["watch_words"] == [s1, s2]
    healthy = {"gate": {"rounds": []}}
    ST._said_watch(healthy)
    assert "watch_words" not in healthy


def test_the_retry_one_size_coarser_is_decided_by_the_plan_not_the_clock(tmp_path, monkeypatch):
    """WATCH-1: with the run's own end already passed on the clock, the retry still runs (joined tree 3: the cube line
    took the retry's clock stop out on every path, the legacy one too)."""
    from meshpipeline.cad.alpha_wrap import wrap as WR
    from meshpipeline.engines.bodyfit import wrapped_run as WRP
    calls: list = []

    def fake_once(ws, spec, record, **kw):
        calls.append(dict(spec.get("wrap") or {}))
        record["wrap"] = {"alpha_mm": 2.0, "wall_triangles": 100_000, "refused": "no sound round"}
        return None
    monkeypatch.setattr(WRP, "_run_once", fake_once)
    args = {"stage": None, "route": None, "keep": None, "restore": None, "prepare": None, "bashrc": "",
            "share_by": 0.0, "threads": 1, "log_lines": [], "budget_s": 6 * 3600.0}
    record: dict = {}
    WRP.run(tmp_path, {"wrap": {}}, record, deadline=time.monotonic() - 60.0, **args)
    assert len(calls) == 2 and calls[1]["alpha_min_mm"] == pytest.approx(WRP.RETRY_ALPHA_FACTOR * 2.0)
    monkeypatch.setattr(WR, "WATCHED", [False])
    calls.clear()
    record = {}
    WRP.run(tmp_path, {"wrap": {}}, record, deadline=time.monotonic() - 60.0, **args)
    assert len(calls) == 2 and record["wrap"]["retry_coarser"]["tried"]


def _box_and_speck(gmsh):
    """A 10 mm box and a loose 0.2 mm sphere (a speck) in one gmsh model, synchronized: (box faces, speck faces)."""
    gmsh.model.add("t")
    b = gmsh.model.occ.addBox(0, 0, 0, 10, 10, 10)
    s = gmsh.model.occ.addSphere(30, 30, 30, 0.1)
    gmsh.model.occ.synchronize()
    box = sorted(abs(int(t)) for _d, t in gmsh.model.getBoundary([(3, b)], oriented=False))
    speck = sorted(abs(int(t)) for _d, t in gmsh.model.getBoundary([(3, s)], oriented=False))
    return box, speck


def _fake_wall(gmsh, bare_on: list[int], calls: list):
    """A wall mesh that meshes every face and leaves the faces bare_on bare, raising as gmsh does on the first try."""
    def run(g, spec, rec, wall):
        gmsh.model.mesh.generate(2)
        gmsh.model.mesh.clear([(2, s) for s in bare_on])
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("The 1D mesh seems not to be forming a closed loop")
    return run


@pytest.mark.parametrize("bad_on_the_wall", [False, True])
def test_a_face_that_cannot_be_meshed_is_mended_where_it_is(monkeypatch, bad_on_the_wall):
    """WALL-tmp27: the wall mesh goes on past a bad face; a loose speck far under a wall cell is left out and said, a
    bare face joined to the meshed wall is kept bare and the file goes on to the wrap."""
    import gmsh

    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    BM._start(gmsh, 1)
    try:
        gmsh.option.setNumber("Mesh.MeshSizeMax", 2.0)
        box, speck = _box_and_speck(gmsh)
        bare = speck + (box[:1] if bad_on_the_wall else [])
        calls: list = []
        monkeypatch.setattr(BM, "_mesh_wall", _fake_wall(gmsh, bare, calls))
        rec: dict = {}
        ok = BM._mesh_wall_or_mend(gmsh, {"wall_m": 2.0 / BM.MM}, rec)
        assert gmsh.option.getNumber("General.AbortOnError") == 2      # put back as it was
        bf = rec["bare_faces"]
        assert len(calls) == 2 and bf["count"] == len(bare) and bf["specks"]["faces"] == speck
        assert bf["specks"]["pieces"] == 1 and bf["specks"]["largest_mm"] < 0.5
        if bad_on_the_wall:
            # WALL-tmp30: a bare face joined to the meshed wall is filled from its own surface, and the wall goes on
            assert ok and bf["left"] == 0 and bf["patched"]["faces"] == box[:1]
        else:
            assert ok and bf["mended"] and bf["left"] == 0
            words = BM.specks_words(rec)
            assert words.startswith("1 tiny loose piece of the drawing") and "left out of the wall" in words
    finally:
        gmsh.finalize()


def test_a_wall_with_no_bad_face_meshes_once_and_says_nothing(monkeypatch):
    import gmsh

    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    BM._start(gmsh, 1)
    try:
        gmsh.option.setNumber("Mesh.MeshSizeMax", 2.0)
        _box_and_speck(gmsh)
        calls: list = []
        monkeypatch.setattr(BM, "_mesh_wall", lambda g, s, r, w: (gmsh.model.mesh.generate(2), calls.append(1)))
        rec: dict = {}
        assert BM._mesh_wall_or_mend(gmsh, {"wall_m": 2.0 / BM.MM}, rec)
        assert calls == [1] and "bare_faces" not in rec and BM.specks_words(rec) == ""
    finally:
        gmsh.finalize()


def test_the_stage_output_carries_each_childs_newest_line_and_each_loops_count(tmp_path, monkeypatch, capsys):
    """WALL-tmp28: whoever watches the wall stage as one child sees its progress - the wrap program's counter lines are
    echoed to the stage's output, and a loop says its count."""
    from meshpipeline.cad.alpha_wrap import watched as WA
    busy = _exe(tmp_path, "busy", ["for i in 1 2 3 4; do echo \"[aw] gates $i\"; sleep 0.4; done"])
    got = WA.run_child([busy], "wrap_fine", log_path=tmp_path / "b.log", counters=WA.WRAP_COUNTER, poll_s=0.2)
    assert got.returncode == 0
    out = capsys.readouterr().out
    echoed = [ln for ln in out.splitlines() if ln.startswith("[wrap_fine] [aw] gates ")]
    assert len(echoed) >= 2 and len(set(echoed)) == len(echoed)
    monkeypatch.setattr(WA, "SAY_EVERY_S", 0.0)
    loop = WA.Loop("the gate")
    assert not loop.tick(7)
    assert "[wall] the gate: 7" in capsys.readouterr().out


def test_the_cad_wall_mesh_prints_a_line_per_face_it_meshes(capfd):
    """WALL-tmp28: the CAD wall's 2D mesh prints each face it meshes (and its pass) on the stage's output."""
    import gmsh

    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    BM._start(gmsh, 1)
    try:
        gmsh.option.setNumber("Mesh.MeshSizeMax", 2.0)
        _box_and_speck(gmsh)
        BM._mesh_wall(gmsh, {"wall_m": 2.0 / BM.MM, "estimated_cells": 10**9}, {}, None)
        assert gmsh.option.getNumber("General.Verbosity") == 3          # put back
    finally:
        gmsh.finalize()
    out = capfd.readouterr().out
    assert "[surface] wall mesh pass 1" in out
    assert sum("Meshing surface" in ln for ln in out.splitlines()) >= 7


@pytest.mark.parametrize("poll_s", [0.2, 5.0])
def test_a_wrap_heading_far_past_its_plan_is_stopped_by_its_count(tmp_path, poll_s):
    """WALL-tmp29: past its count cap the wrap is stopped as beyond its plan - caught running, or judged by the count it
    printed when it ended between two looks (the same verdict either way: repeatable)."""
    from meshpipeline.cad.alpha_wrap import watched as WA
    lines = ["for i in 1 2 3 4 5 6; do echo \"[aw] gates $i steiner $((i * 1000))\"; sleep 0.3; done"]
    busy = _exe(tmp_path, "busy", lines if poll_s < 1 else ['echo "[aw] gates 9 steiner 9000"'])
    got = WA.run_child([busy], "wrap_fine", log_path=tmp_path / "b.log", counters=WA.WRAP_COUNTER, poll_s=poll_s,
                       cap=(WA.WRAP_STEINER, 2500.0, "The wrap was heading far past its plan."))
    assert isinstance(got, WA.Beyond) and got.stopped
    assert got.facts["verdict"] == "beyond_plan" and got.facts["count"] > 2500 and got.facts["cap"] == 2500
    under = WA.run_child([busy], "wrap_fine", log_path=tmp_path / "c.log", counters=WA.WRAP_COUNTER, poll_s=poll_s,
                         cap=(WA.WRAP_STEINER, 1e9, "x"))
    assert not isinstance(under, WA.Beyond) and under.returncode == 0


def test_the_wrap_is_held_to_its_plan_and_a_size_beyond_it_takes_the_next_planned_size(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import mesh_ops as MO
    from meshpipeline.cad.alpha_wrap import wrap as WR
    calls: list = []
    said = WR.beyond_words(1.0, 1000)
    assert said.startswith("The wrap at 1 mm was heading for more than 8 times the 1,000 wall triangles")

    def fake(soup, out, alpha, offset, *, timeout, exe=None, faces_plan=None, **_k):
        calls.append((alpha, faces_plan))
        if len(calls) == 1:
            return {"ok": False, "stuck": True, "beyond": True, "by_clock": False, "why": said,
                    "watch": {"words": said, "verdict": "beyond_plan"}}
        return {"ok": True, "faces": 100, "seconds": 10.0}
    monkeypatch.setattr(WR, "run_alphawrap", fake)
    V, F = _box(n=4, size=100.0)
    monkeypatch.setattr(MO, "read_wall", lambda p: (V, F))
    monkeypatch.setattr(WR, "hollow_share", lambda V_, F_, off: {"hollow": False, "share_under_limit": 0.0})
    w = WR.wrap_outside(tmp_path / "s.stl", tmp_path, 1000.0, timeout=1.0, faces_plan=1000.0)
    assert calls[0][1] == 1000.0 and calls[1][0] == pytest.approx(calls[0][0] * WR.TRIP_STEP)
    assert w.record["steps"][0]["beyond_plan"] and w.record["coarser_for_stuck"][0]["words"] == said


# ------------------------------------------------- WALL-tmp31: the wall's plan is one fixed number ----
class _StopAfterPlan(Exception):
    pass


@pytest.mark.parametrize("left_s", [1800.0, 1710.0, 1400.0, 2750.0, 2660.0, 600.0, 3 * 3600.0])
def test_the_wrapped_attempt_plans_the_wall_by_the_fixed_number_whatever_time_is_left(tmp_path, left_s):
    """The time left at the attempt's start (a slower step before it, a shorter or longer job) never reaches the wall:
    the stage gets the same seconds and attempt minutes every time."""
    from meshpipeline.engines.bodyfit import plan as P
    from meshpipeline.engines.bodyfit import wrapped_run as WRP
    got: list = []

    def stage(ws, name, *, timeout, threads):
        got.append(dict(P.read_spec(ws)["wrap"]))
        raise _StopAfterPlan()
    spec = {"wrap": {"allowed": True}, "layers": 8}
    with pytest.raises(_StopAfterPlan):
        WRP._run_once(tmp_path, spec, {}, stage=stage, route=None, keep=None, restore=None, prepare=None, bashrc="",
                      deadline=time.monotonic() + left_s, share_by=0.0, threads=1, log_lines=[], budget_s=None)
    w = got[0]
    assert w["seconds"] == WRP.wall_plan_seconds(WRP.WALL_PLAN_JOB_S) == 810.0
    assert w["attempt_min"] == 18.0 and w["cap_min"] is None
    assert w["plan_rule"] == "WALL-tmp31" and w["plan_job_s"] == 1800.0


def test_the_wrap_stage_sizes_by_its_fixed_plan_never_the_callers_seconds(tmp_path, monkeypatch):
    """Whatever seconds the caller hands the stage, the first wrap's faces allowed are the same count."""
    from meshpipeline.cad.alpha_wrap import mesh_ops as MO
    from meshpipeline.cad.alpha_wrap import stage as ST
    from meshpipeline.cad.alpha_wrap import wrap as WR
    seen: list = []

    def first_size(soup, workdir, diag, area, *, seconds, **_k):
        seen.append(seconds)
        raise _StopAfterPlan()
    monkeypatch.setattr(WR, "first_size", first_size)
    V, F = _box(n=4, size=100.0)
    MO.write_stl(tmp_path / "in.stl", V / 1000.0, F)
    for caller_s in (300.0, 810.0, 2400.0):
        with pytest.raises(_StopAfterPlan):
            ST.run_wrap_wall(tmp_path / "in.stl", tmp_path / f"w{int(caller_s)}", hmax_mm=10.0, hmin_mm=1.0,
                             timeout_s=caller_s)
    assert seen == [ST.FIRST_PRICE_SHARE * ST.PLAN_S] * 3
