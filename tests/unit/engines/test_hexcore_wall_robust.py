# Responsibility: Verify the hex core's wall stage and wrap keep to their time and never stop on a defective file
# (WALL-tmp1..3): the CAD wall's share and second way (WALL-tmp1), the wrapped wall fitted to the attempt's minutes
# (WALL-tmp2), the wrap's first size and clock (WALL-tmp3).
# Boundaries: pure parts with mmgs and the stages handed in as fakes; no mesher, no native program.
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from meshpipeline.cad.alpha_wrap import remesh as RM
from meshpipeline.engines.bodyfit import wrapped_run as WRP


@pytest.fixture(autouse=True)
def _priced_wrap_size(monkeypatch):
    """These tests hold the time price of the wrap's size (WALL-tmp3/14), off by default since WRAP-SIZE-1."""
    from meshpipeline.cad.alpha_wrap import wrap as _WR
    monkeypatch.setattr(_WR, "PRICED_SIZE", [True])


def _box(n: int = 6, size: float = 10.0) -> tuple[np.ndarray, np.ndarray]:
    """A closed outward box of 12 n^2 triangles."""
    from meshpipeline.cad.alpha_wrap.mesh_ops import weld
    T = []
    g = np.linspace(0.0, size, n + 1)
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
                    T += [(q[0], q[1], q[2]), (q[0], q[2], q[3])]
    V, F = weld(np.array(T), tol=1e-9)
    nrm = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    inward = np.einsum("ij,ij->i", nrm, V[F].mean(axis=1) - size / 2) < 0
    F[inward] = F[inward][:, [0, 2, 1]]
    return V, F


# ------------------------------------------------- WALL-tmp1: the CAD wall stage keeps its share, never ends the run ----
def _fake_stage(results: list, calls: list):
    """A runner._stage stand-in: each call takes the next result ((exit, record) or an exception to raise)."""
    import subprocess

    def stage(ws, name, *, threads, extra=(), timeout=None):
        calls.append({"name": name, "extra": tuple(extra), "timeout": timeout})
        r = results.pop(0)
        if isinstance(r, subprocess.TimeoutExpired):
            raise r
        return r
    return stage


def test_the_run_plans_by_the_jobs_time_never_past_its_own_cap():
    from meshpipeline.engines.bodyfit import runner as R
    # the lab sweep: a 6-hour job, a 45-minute run - the wrapped attempt planned 60 minutes
    assert R.run_budget({"time_budget_s": 21590.0}, 2700) == 2700.0
    assert R.run_budget({"time_budget_s": 1800.0}, 2700) == 1800.0
    assert R.run_budget({}, 2700) == 2700.0


def test_a_wall_stage_that_stops_on_the_file_is_run_again_the_second_way(tmp_path, monkeypatch):
    import time

    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    from meshpipeline.engines.bodyfit import runner as R
    calls: list = []
    first = (BM.FAILED, {"why": "gmsh stopped: Exception: Impossible to mesh periodic surface 12", "seconds": 4.0})
    monkeypatch.setattr(R, "_stage", _fake_stage([first, (0, {"triangles": 900, "seconds": 6.0})], calls))
    rc, rec = R._surface_or_heal(tmp_path, wall_by=time.monotonic() + 600, threads=2)
    assert rc == 0 and [c["extra"] for c in calls] == [(), ("heal",)]
    assert rec["first_way"]["exit"] == BM.FAILED and "periodic surface" in rec["first_way"]["why"]
    assert rec["first_way"]["rule"] == "WALL-tmp1"


def test_a_wall_stage_that_dies_on_a_signal_is_caught_and_the_file_wrapped(tmp_path, monkeypatch):
    import time

    from meshpipeline.engines.bodyfit import runner as R
    calls: list = []
    died = (-11, {"ok": False, "why": "the surface step stopped (exit -11)"})
    monkeypatch.setattr(R, "_stage", _fake_stage([died, died], calls))
    rc, rec = R._surface_or_heal(tmp_path, wall_by=time.monotonic() + 600, threads=2)
    assert rc == -11 and len(calls) == 2 and rec["signal"] == 11 and rec["first_way"]["signal"] == 11
    assert "signal 11" in rec["why"]
    go, _why = WRP.wanted({"wrap": {"allowed": True}}, rc)
    assert go and WRP.reason_of({}, rc, rec) == WRP.REASON_WALL_DIED
    from meshpipeline.cad.alpha_wrap.words import why_wrapped
    assert "stopped on its faces" in why_wrapped(WRP.reason_of({}, rc, rec))


def test_a_wall_stage_stopped_by_its_watch_is_not_run_again_and_the_file_wrapped(tmp_path, monkeypatch):
    from meshpipeline.engines.bodyfit import runner as R
    from meshpipeline.sandbox.safe_exec import StalledExpired
    calls: list = []
    monkeypatch.setattr(R, "_stage", _fake_stage([StalledExpired(["x"], None, silence_s=900.0, ran_s=1000.0)], calls))
    rc, rec = R._surface_or_heal(tmp_path, threads=2)
    # INT-tmp48: no share of the time is given to the stage (no limit passed); stopped by its watch, the wrap takes it
    assert rc == R.WALL_STOPPED_RC and len(calls) == 1 and rec["stopped"] == "stall"
    assert calls[0]["timeout"] is None and "time limit" not in rec["why"] and "no progress" in rec["why"]
    go, _why = WRP.wanted({"wrap": {"allowed": True}}, rc)
    assert go and WRP.reason_of({}, rc, rec) == WRP.REASON_WALL_SLOW
    from meshpipeline.cad.alpha_wrap.words import why_wrapped
    assert "stopped making progress" in why_wrapped(WRP.REASON_WALL_SLOW)


def test_a_file_that_is_not_closed_is_not_run_the_second_way(tmp_path, monkeypatch):
    import time

    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    from meshpipeline.engines.bodyfit import runner as R
    calls: list = []
    loose = (BM.NOT_CLOSED, {"why": "loose faces", "loose_faces": 12})
    monkeypatch.setattr(R, "_stage", _fake_stage([loose], calls))
    rc, _rec = R._surface_or_heal(tmp_path, wall_by=time.monotonic() + 600, threads=2)
    assert rc == BM.NOT_CLOSED and len(calls) == 1


def test_the_second_way_meshes_a_body_with_periodic_faces_and_says_so(tmp_path):
    # a cylinder and a sphere: a seam (periodic) face each and a pole edge of no length; the second way meshes every
    # face with MeshAdapt and keeps the file as drawn (the kernel's own shape fixes took the pole edge away and left two
    # faces whose edges no longer closed)
    gmsh = pytest.importorskip("gmsh")
    import json

    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        c = gmsh.model.occ.addCylinder(0, 0, 0, 0, 0, 0.1, 0.02)
        s = gmsh.model.occ.addSphere(0, 0, 0.1, 0.03)
        gmsh.model.occ.fuse([(3, c)], [(3, s)])
        gmsh.model.occ.synchronize()
        gmsh.write(str(tmp_path / "body.brep"))
    finally:
        gmsh.finalize()
    (tmp_path / "bodyfit_cad.json").write_text(json.dumps({"file": "body.brep", "to_metres": 1.0}))
    (tmp_path / "bodyfit_spec.json").write_text(json.dumps({
        "wall_m": 0.01, "min_m": 0.0005, "curvature_points": 24, "layers": 5, "estimated_cells": 100_000,
        "budget": 4_000_000, "wall_area_m2": 0.02, "flow_axis": 0}))
    try:
        assert BM.main([str(tmp_path), "surface", "2", "heal"]) == 0
    finally:
        BM.HEAL[0] = False
    rec = json.loads((tmp_path / "bodyfit_surface.json").read_text())
    assert rec["healed"]["rule"] == "WALL-tmp1" and rec["healed"]["algorithm"] == 1
    assert rec["closed"] and rec["open_edges"] == 0 and rec["triangles"] > 100


# ------------------------------------------------------------------ WALL-tmp2: the wrapped wall fits the attempt ----
def test_the_largest_wall_that_fits_is_exactly_what_the_first_pass_check_lets_through():
    for minutes in (20.0, 36.0, 60.0, 90.0):
        n = WRP.fit_triangles(minutes)
        assert n > 0
        check = WRP.early_check({"attempt_min": minutes, "cap_min": 60.0})
        assert check(n, 2 * n) == ""                         # it fits
        assert check(n + 50_000, 2 * n) != ""                 # a little more does not
    # the 60-minute attempt fits about 1.2 M triangles: the old 1.2 M target x 1.3 overshoot (1.56 M) did not
    assert 1_150_000 < WRP.fit_triangles(60.0) < 1_300_000
    assert WRP.fit_triangles(60.0) < WRP.fit_triangles(90.0)
    assert WRP.fit_triangles(0.0) == 0 and WRP.fit_triangles(3.0) == 0


def test_a_first_pass_too_fine_for_the_time_is_remeshed_coarser_not_refused(tmp_path, monkeypatch):
    V, F = _box(n=8)
    made: list = []

    def fake_mmgs(exe, workdir, V_, F_, ref, sv, bounds, *, hmin, hmax, timeout):
        made.append(hmax)
        return _box(n=20) if len(made) == 1 else _box(n=10)  # 4,800 triangles first, then 1,200
    monkeypatch.setattr(RM, "_mmgs", fake_mmgs)
    monkeypatch.setattr(RM, "smooth_crossings", lambda W, G: (W, {"rounds": [0]}))
    # the time fits 1,300 triangles: the second pass aims at 1,000 (1,300 / 1.3), under the usual target of 3,000; the
    # early check (the same prediction) then lets it through
    seen: list = []

    def early(n_pred, first_n):
        seen.append(n_pred)
        return "" if n_pred <= 1300 else "too big for the time"
    W, G, rec = RM.remesh(V, F, tmp_path, hmax=2.0, hmin=0.01, thin_floor=0.01, timeout=60, exe="mmgs",
                          target=3000, early=early, fit=1300)
    assert len(made) == 2 and seen == [1300]
    lim = rec["budget_limited"]
    assert lim["target"] == 1000 and lim["first_triangles"] == 4800 and lim["triangles"] == len(G)
    tf = lim["time_fit"]
    assert (tf["rule"], tf["fit_triangles"], tf["target_planned"]) == ("WALL-tmp2", 1300, 3000)
    # the first pass already aimed at the time's target (WALL-tmp7); the second coarser again by the overshoot's root
    f0 = rec["first_pass_aimed"]["scale"] if "first_pass_aimed" in rec else 1.0
    assert made[0] == pytest.approx(2.0 * f0, rel=1e-3)
    assert made[1] == pytest.approx(made[0] * np.sqrt(4800 / 1000))
    from meshpipeline.cad.alpha_wrap.words import delivered_words
    said = delivered_words({"remesh": rec, "reason": "not_closed"})
    assert "fit the time and memory this run has" in said and "1,200 wall triangles instead of" in said


def test_a_wall_that_fits_the_usual_target_is_not_made_coarser_by_the_time(tmp_path, monkeypatch):
    V, F = _box(n=8)
    made: list = []

    def fake_mmgs(exe, workdir, V_, F_, ref, sv, bounds, *, hmin, hmax, timeout):
        made.append(hmax)
        return _box(n=20) if len(made) == 1 else _box(n=12)
    monkeypatch.setattr(RM, "_mmgs", fake_mmgs)
    monkeypatch.setattr(RM, "smooth_crossings", lambda W, G: (W, {"rounds": [0]}))
    _W, _G, rec = RM.remesh(V, F, tmp_path, hmax=2.0, hmin=0.01, thin_floor=0.01, timeout=60, exe="mmgs",
                            target=1000, early=lambda n, f: "", fit=10_000_000)
    assert rec["budget_limited"]["target"] == 1000 and "time_fit" not in rec["budget_limited"]


def test_a_wall_far_coarser_than_its_first_pass_is_still_delivered_and_said(tmp_path, monkeypatch):
    V, F = _box(n=8)
    made: list = []

    def fake_mmgs(exe, workdir, V_, F_, ref, sv, bounds, *, hmin, hmax, timeout):
        made.append(hmax)
        return _box(n=20) if len(made) == 1 else _box(n=4)
    monkeypatch.setattr(RM, "_mmgs", fake_mmgs)
    monkeypatch.setattr(RM, "smooth_crossings", lambda W, G: (W, {"rounds": [0]}))
    # 4,800 triangles made, 130 fit: 100 aimed - 6.9 times coarser than the first pass; never a step-aside on size alone
    _W, _G, rec = RM.remesh(V, F, tmp_path, hmax=2.0, hmin=0.01, thin_floor=0.01, timeout=60, exe="mmgs",
                            target=3000, early=lambda n, f: "", fit=130)
    assert len(made) == 2 and rec["budget_limited"]["time_fit"]["far_coarser"] is True
    from meshpipeline.cad.alpha_wrap.words import delivered_words
    assert "much coarser than planned" in delivered_words({"remesh": rec, "reason": "not_closed"})


def test_the_wrap_stage_hands_the_attempts_fit_to_the_remesh(monkeypatch):
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    # WALL-tmp34: the time fit is behind its switch (default off); switched on, exactly as before
    monkeypatch.setattr(BM, "TIME_FIT", [True])
    assert BM._fit_triangles({}) is None
    assert BM._fit_triangles({"attempt_min": 60.0}) == WRP.fit_triangles(60.0)
    # the user asked for the detail: the wall is not held to the time
    assert BM._fit_triangles({"attempt_min": 60.0, "budget_lifted": True}) is None
    # ...and route P's memory: 5 layers on a 19 GB room with 2 M planned cells hold (19 - 0.6 - 2.4) GB / 6 KB =
    # 2.67 M triangles (time binds); with 12 M planned cells, 667 k (memory binds) - the lab sweep's 956 k walls failed
    spec = {"layers": 5, "estimated_cells": 2_000_000}
    assert BM._fit_triangles({"attempt_min": 60.0}, spec, room=19e9) == WRP.fit_triangles(60.0)
    spec12 = {"layers": 5, "estimated_cells": 12_000_000}
    assert BM._fit_triangles({"attempt_min": 60.0}, spec12, room=19e9) == 666_666
    assert BM._fit_triangles({}, spec12, room=19e9) == 666_666
    # a plan that alone fills the machine: the wall is not squeezed for it (route P says so itself)
    assert BM._fit_triangles({}, {"layers": 5, "estimated_cells": 16_000_000}, room=19e9) is None


# ---------------------------------------------------------- WALL-tmp3: the wrap's first size fits its time ----
def test_a_wrap_time_limit_is_never_said_as_negative(tmp_path, monkeypatch):
    import subprocess

    from meshpipeline.cad.alpha_wrap import wrap as WR
    monkeypatch.setattr(WR, "WATCHED", [False])        # the old clocked run (WATCH-1 replaced it)
    assert WR.time_words(-60.0) == "0 seconds" and WR.time_words(45.0) == "45 seconds"
    assert WR.time_words(60.0) == "60 seconds" and WR.time_words(2700.0) == "45 minutes"
    assert WR.time_words(100.0) == "2 minutes"

    def slow(*a, **k):
        raise subprocess.TimeoutExpired(a[0], k.get("timeout"))
    monkeypatch.setattr(WR.subprocess, "run", slow)
    r = WR.run_alphawrap(tmp_path / "s.stl", tmp_path / "o.stl", 1.0, 0.1, timeout=-55.0, exe="wrapper")
    # the lab sweep's "did not finish within -1 minutes": the time it was given, never below the floor
    assert not r["ok"] and r["why"] == "the wrap did not finish within 30 seconds" and r["by_clock"]


def test_a_small_wrap_keeps_its_usual_size_and_runs_no_probe(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import wrap as WR

    def never(*a, **k):
        raise AssertionError("no probe for a wrap that fits")
    monkeypatch.setattr(WR, "run_alphawrap", never)
    # a 1 m part, 1 m^2 of surface: alpha 1.7 mm, at most 4 x 1e6 / 3 = 1.3 M faces, priced near 11 minutes - a
    # tenth of two hours, so even a file ten times slower per face fits
    a, rec = WR.first_size(tmp_path / "s.stl", tmp_path, 1732.0, 1e6, seconds=7200.0)
    assert a == pytest.approx(WR.sizes(1732.0)[0]) and "probe" not in rec and rec["rule"] == "WALL-tmp3"


def test_a_wrap_priced_inside_its_time_is_still_probed_when_a_slow_file_would_not_fit(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import wrap as WR
    probes: list = []

    def probe(soup, out, alpha, offset, *, timeout, exe=None, **_k):
        probes.append(alpha)
        return {"ok": True, "faces": int(1.4 * 1e6 / alpha ** 2), "seconds": 40.0}    # slow for its faces
    monkeypatch.setattr(WR, "run_alphawrap", probe)
    # the same part with 20 minutes: priced inside them, but not ten times over - the probe reads this file's own time
    a, rec = WR.first_size(tmp_path / "s.stl", tmp_path, 1732.0, 1e6, seconds=1200.0)
    assert len(probes) == 1 and rec["by_time"] and a > WR.sizes(1732.0)[0]


def test_a_wrap_too_big_for_its_time_starts_coarser_from_a_probe(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import wrap as WR
    diag, area = 5369.0, 5.1e7            # an aircraft of open surfaces: 1.8 M alpha^2 of area
    probes: list = []

    def probe(soup, out, alpha, offset, *, timeout, exe=None, **_k):
        probes.append((alpha, offset))
        return {"ok": True, "faces": int(2.8 * area / alpha ** 2), "seconds": 1.0}    # quick: the faces decide
    monkeypatch.setattr(WR, "run_alphawrap", probe)
    a0 = WR.sizes(diag)[0]
    a, rec = WR.first_size(tmp_path / "s.stl", tmp_path, diag, area, seconds=480.0)
    assert not rec["by_time"]
    assert len(probes) == 1 and probes[0][0] == pytest.approx(8 * a0) and probes[0][1] == pytest.approx(0.8 * a0)
    assert rec["probe"]["faces_per_area"] == pytest.approx(2.8, rel=1e-3)
    # the first wrap's predicted faces at the coarser size are priced within its time
    faces = WR.FACES_MARGIN * 2.8 * area / a ** 2
    assert WR.wrap_seconds(faces) == pytest.approx(480.0, rel=0.01)
    assert rec["coarser"] > 2 and a <= WR.ALPHA_MAX_SHARE * diag
    # the same sizes and time give the same size (repeatable)
    assert WR.first_size(tmp_path / "s.stl", tmp_path, diag, area, seconds=480.0)[0] == a
    from meshpipeline.cad.alpha_wrap.words import delivered_words
    said = delivered_words({"first_size": rec, "reason": "not_closed"})
    assert "finishes in the time this run has" in said


def test_a_probe_slow_for_its_faces_makes_the_wrap_coarser_on_a_ladder_of_sizes(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import wrap as WR
    taken = [25.0]

    def probe(soup, out, alpha, offset, *, timeout, exe=None, **_k):
        return {"ok": True, "faces": 14_714, "seconds": taken[0]}
    monkeypatch.setattr(WR, "run_alphawrap", probe)
    # a thin open tube (451 mm, 1.5e5 mm^2): few faces, but 25 s for them at 8 x the size
    a0 = WR.sizes(451.0)[0]
    a, rec = WR.first_size(tmp_path / "s.stl", tmp_path, 451.0, 1.5e5, seconds=486.0)
    assert rec["by_time"] and rec["probe"]["seconds"] == 25.0
    # 8 x (25 / 486)^(1/2.6) = 2.55 times the size, taken up the sqrt-2 ladder: 2.83
    assert a / a0 == pytest.approx(2.0 ** 1.5)
    # a slightly different clock gives the same size
    taken[0] = 27.0
    assert WR.first_size(tmp_path / "s.stl", tmp_path, 451.0, 1.5e5, seconds=486.0)[0] == pytest.approx(a)


def test_the_first_wrap_is_priced_from_counts_never_the_probes_seconds(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import wrap as WR
    taken = [1.0]
    # an owner-like vehicle: 1631 mm, 0.5 faces per alpha^2 of area, a 104k-triangle soup, 265 s planned
    diag, k = 1631.0, 0.5028
    a0 = WR.sizes(diag)[0]
    area = 7994 * (8 * a0) ** 2 / k

    def probe(soup, out, alpha, offset, *, timeout, exe=None, **_k):
        return {"ok": True, "faces": int(k * area / alpha ** 2), "seconds": taken[0]}
    monkeypatch.setattr(WR, "run_alphawrap", probe)
    got = []
    for t in (1.0, 4.6, 60.0):
        # an idle machine, the loaded sweep VM's 4.6 s, a very slow one: the same size - the seconds are not read
        taken[0] = t
        a, rec = WR.first_size(tmp_path / "s.stl", tmp_path, diag, area, seconds=265.0, soup_triangles=103_898)
        got.append(a)
        assert rec["price_rule"] == "WALL-tmp14" and rec["probe"]["seconds_measured"] == t
    assert got[0] == got[1] == got[2]
    # the vehicle fits at its own size (the loaded VM's probe reading had doubled it)
    assert got[0] == pytest.approx(a0) and rec["priced_s"] <= 265.0
    # a short plan: coarser, by the square root of the faces' overshoot, its priced time then the plan
    a, rec = WR.first_size(tmp_path / "s.stl", tmp_path, diag, area, seconds=150.0, soup_triangles=103_898)
    # (WALL-tmp21: taken on the quarter-octave ladder - priced at or under the plan, within one step)
    assert a > a0 and 0.75 * 150.0 <= rec["priced_s"] <= 150.0 * 1.01
    assert a / a0 == pytest.approx(WR.LADDER_STEP ** rec["ladder_step"], rel=1e-6)
    # the price grows with the soup read and the skin made
    assert WR.wrap_price(1e6, 1e6) > WR.wrap_price(1e6, 1e5) > WR.wrap_price(1e5, 1e5)
    assert WR.wrap_price(WR.faces_for_price(400.0, 2e5), 2e5) == pytest.approx(400.0, rel=1e-6)
    assert WR.faces_for_price(10.0, 0) == WR.PRICE_FACES_FLOOR


def test_a_probe_that_goes_inside_the_body_starts_the_wrap_at_its_size(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import mesh_ops as MO
    from meshpipeline.cad.alpha_wrap import wrap as WR

    def probe(soup, out, alpha, offset, *, timeout, exe=None, **_k):
        Path(out).write_text("skin")
        return {"ok": True, "faces": 14_714, "seconds": 25.0}
    monkeypatch.setattr(WR, "run_alphawrap", probe)
    V, F = _box(n=4, size=100.0)
    monkeypatch.setattr(MO, "read_wall", lambda p: (V, F))
    monkeypatch.setattr(WR, "hollow_share", lambda V_, F_, off: {"hollow": True, "share_under_limit": 0.25})
    # a thin open tube 451 mm long: at 3.6 mm the skin already went inside it, so every finer size would too
    a, rec = WR.first_size(tmp_path / "s.stl", tmp_path, 451.0, 1.5e5, seconds=480.0)
    assert a == pytest.approx(8 * WR.sizes(451.0)[0]) and rec["probe"]["hollow"] and rec["coarser"] == 8.0
    assert not (tmp_path / "wrap_probe.stl").exists()


def test_a_wrap_too_slow_at_its_size_goes_coarser_inside_its_time_never_past_the_clock(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import mesh_ops as MO
    from meshpipeline.cad.alpha_wrap import wrap as WR
    monkeypatch.setattr(WR, "WATCHED", [False])        # the old clocked run (WATCH-1 replaced it)
    calls: list = []
    clock = [1000.0]
    monkeypatch.setattr(WR.time, "monotonic", lambda: clock[0])

    def fake(soup, out, alpha, offset, *, timeout, exe=None, **_k):
        calls.append((alpha, offset, timeout))
        if len(calls) == 1:
            clock[0] += timeout                      # the first size used all it was given
            return {"ok": False, "why": "slow", "by_clock": True, "seconds": timeout}
        clock[0] += 10.0
        return {"ok": True, "faces": 100, "seconds": 10.0}
    monkeypatch.setattr(WR, "run_alphawrap", fake)
    V, F = _box(n=4, size=100.0)
    monkeypatch.setattr(MO, "read_wall", lambda p: (V, F))
    monkeypatch.setattr(WR, "hollow_share", lambda V_, F_, off: {"hollow": False, "share_under_limit": 0.0})
    w = WR.wrap_outside(tmp_path / "s.stl", tmp_path, 1000.0, timeout=600.0)
    # the first size got 75% of the time (WALL-tmp17: its stop past its plan), so a coarser one had the rest; its
    # offset is a tenth of its size. WALL-tmp21: the next size is the PLANNED one, five quarter-octave rungs coarser,
    # given all that is left - never one read off the clock (a trip, said)
    assert WR.TRIP_STEP == pytest.approx(2.0 ** 1.25) and WR.FIRST_STOP_SHARE == pytest.approx(0.75)
    nxt = 2.0 ** 1.25
    assert calls[0][2] == pytest.approx(450.0) and calls[1][0] == pytest.approx(nxt)
    assert calls[1][1] == pytest.approx(0.1 * nxt) and calls[1][2] == pytest.approx(150.0)
    assert w.record["coarser_for_time"] and w.record["steps"][0]["too_slow"]
    from meshpipeline.cad.alpha_wrap.words import delivered_words
    assert "made coarser" in delivered_words({"wrap": w.record, "sealed_gap_mm": 4.0, "reason": "not_closed"})

    # WALL-tmp13: with the clock spent after a slow wrap, a coarser wrap is still made (its minimum time, the clock
    # only the safety stop, sized to finish in it); WALL-tmp17: one that gives nothing is tried twice as coarse up to
    # the largest size allowed (25 mm here), refused only past it
    clock[0] = 0.0
    calls.clear()

    def spend(soup, out, alpha, offset, *, timeout, exe=None, **_k):
        calls.append((alpha, timeout))
        clock[0] += 1e6
        return {"ok": False, "why": f"the wrap did not finish within {WR.time_words(timeout)}", "by_clock": True}
    monkeypatch.setattr(WR, "run_alphawrap", spend)
    with pytest.raises(WR.WrapRefused) as exc:
        WR.wrap_outside(tmp_path / "s.stl", tmp_path, 1000.0, timeout=600.0)
    # WALL-tmp21: the planned next size (never one read off the clock), then doubled up to the coarsest the plan
    # allows (25 mm here), which is always given LAST_WRAP_S - and only a program that makes nothing even then is a
    # stop, said as that and never as time
    a1 = 2.0 ** 1.25
    assert [round(c[0], 6) for c in calls] == [1.0] + [round(a1 * 2 ** k, 6) for k in range(4)] + [25.0]
    assert all(c[1] == WR.WRAP_MIN_SECONDS for c in calls[1:-1]) and calls[-1][1] == WR.LAST_WRAP_S
    assert not exc.value.record["by_clock"] and exc.value.record["stuck"] and "coarsest size" in exc.value.words
    # ...and with no time at all when the wrap begins, it starts at the coarsest size, given LAST_WRAP_S, and a skin
    # there is the wall, said as made coarser for the time
    calls.clear()
    clock[0] = 0.0
    monkeypatch.setattr(WR, "run_alphawrap", lambda soup, out, alpha, offset, *, timeout, exe=None, **_k:
                        calls.append((alpha, timeout)) or {"ok": True, "faces": 100, "seconds": 1.0})
    w = WR.wrap_outside(tmp_path / "s.stl", tmp_path, 1000.0, timeout=10.0)
    assert calls == [(25.0, WR.LAST_WRAP_S)] and w.record["coarser_for_time"]
    assert w.record["steps"][0]["coarsest_for_time"]
    # ...and when that coarser wrap gives a skin, it is the wall, said as made coarser for the time
    calls.clear()
    clock[0] = 0.0

    def spend_then_ok(soup, out, alpha, offset, *, timeout, exe=None, **_k):
        calls.append((alpha, timeout))
        if len(calls) == 1:
            clock[0] += 1e6
            return {"ok": False, "why": "slow", "by_clock": True}
        return {"ok": True, "faces": 100, "seconds": 10.0}
    monkeypatch.setattr(WR, "run_alphawrap", spend_then_ok)
    w = WR.wrap_outside(tmp_path / "s.stl", tmp_path, 1000.0, timeout=600.0)
    assert w.alpha == pytest.approx(a1) and w.record["coarser_for_time"]


def test_the_finer_gap_wrap_is_planned_from_counts_not_the_clock(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import wrap as WR

    def never(*a, **k):
        raise AssertionError("no finer wrap past the time")
    monkeypatch.setattr(WR, "run_alphawrap", never)
    # every size the floods judge holds (the same enclosed volume)
    monkeypatch.setattr(WR, "flood_closed", lambda V_, F_, alphas, **k: {
        "sizes": [{"alpha_mm": a, "judged": True, "enclosed_mm3": 1e6} for a in alphas]})
    V, F = _box(n=40, size=100.0)
    priced = 2.0 * WR.wrap_seconds(len(F))
    # WALL-tmp13: the held wrap's MEASURED seconds are not read - a slow machine (1000 s) and a fast one (1 s) plan the
    # same finer wrap, priced from the skin's faces (sqrt 2 finer: twice the price)
    for measured in (1.0, 1000.0):
        held = WR.Wrapped(V, F, 2.0, 0.2, {"steps": [{"alpha_mm": 2.0, "seconds": measured}]})
        out = WR.smallest_gap(tmp_path / "s.stl", tmp_path, held, seconds=0.9 * priced, soup=(V, F))
        assert out is held and out.record["gap"]["stopped"] == "time"
        assert out.record["gap"]["predicted_s"] == pytest.approx(priced, abs=0.06)
        assert "too large to mesh in a sensible time" in WR.gap_words(out.record["gap"])
    # within its plan with the wrap's share spent on the clock: still made (the clock is only its safety stop; here the
    # program fails - the held wrap stands, said)
    monkeypatch.setattr(WR, "run_alphawrap", lambda *a, **k: {"ok": False, "why": "x"})
    out = WR.smallest_gap(tmp_path / "s.stl", tmp_path, held, seconds=100.0, timeout=10.0, soup=(V, F))
    assert out.record["gap"]["stopped"] == "failed"


# ------------------------------------------------- WALL-tmp4: route P fits the machine by its fill, then fewer layers ----
def _p_case(monkeypatch, tmp_path, *, tris: int, room_gb: float, hexcore: bool):
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    monkeypatch.setattr(BM, "_wall_triangles", lambda ws: tris)
    monkeypatch.setattr(BM, "tier_room", lambda spec, need=None: (room_gb * 1e9, {}))   # LAD-cfd-tmp71: the plan's machine
    monkeypatch.setattr(BM, "HEXCORE", [hexcore])
    return BM


def test_route_p_with_the_cube_fill_is_priced_by_its_band_not_the_plan(tmp_path, monkeypatch):
    # lab sweep b001_002: a 955,968-triangle wrapped wall, 1 layer, a plan of 15.9 M cells, 18.4 GB to spare
    BM = _p_case(monkeypatch, tmp_path, tris=955_968, room_gb=18.38, hexcore=True)
    spec = {"layers": 1, "estimated_cells": 15_916_867}
    rec: dict = {}
    assert BM._p_fits(tmp_path, spec, rec) and "memory_fit" not in rec and spec["layers"] == 1
    assert rec["p_fill_cells_estimate"] == int(3.0 * 955_968) and rec["p_memory_estimate_gb"] < 6.0
    # the same wall filled with tetrahedra everywhere keeps the plan's count: refused, in plain words, as before
    BM = _p_case(monkeypatch, tmp_path, tris=955_968, room_gb=18.38, hexcore=False)
    rec = {}
    assert not BM._p_fits(tmp_path, {"layers": 1, "estimated_cells": 15_916_867}, rec)
    assert "20.8 GB" in rec["why"] and "18.4 GB to spare" in rec["why"]


def test_route_p_builds_the_most_layers_that_fit_and_says_so(tmp_path, monkeypatch):
    # 1 M wall triangles, 10 layers asked, 8 GB to spare: 0.6 GB + 1.2 KB x (1 M x n + 3 M) fits n = 3
    BM = _p_case(monkeypatch, tmp_path, tris=1_000_000, room_gb=8.0, hexcore=True)
    spec = {"layers": 10, "estimated_cells": 30_000_000}
    rec: dict = {}
    assert BM._p_fits(tmp_path, spec, rec)
    fit = rec["memory_fit"]
    assert fit["rule"] == "WALL-tmp4" and fit["layers_asked"] == 10 and fit["layers_used"] == 3 and spec["layers"] == 3
    assert fit["need_gb_used"] <= fit["room_gb"] < fit["need_gb"]
    w = BM.memory_words(fit)        # (LAD-cfd-tmp77: told with the numbers, the largest machine's)
    assert w.startswith("10 wall layers were planned; they need about ") and w.endswith("so 3 were built.")
    # not even one layer fits: the route is given up, said (the run goes on to the next route)
    BM = _p_case(monkeypatch, tmp_path, tris=10_000_000, room_gb=8.0, hexcore=True)
    rec = {}
    assert not BM._p_fits(tmp_path, {"layers": 3, "estimated_cells": 0}, rec) and "skipped here" in rec["why"]


# ------------------------------------------------- WALL-tmp5: a wall that crosses itself is mended where it crosses ----
def _plate_folded(*points):
    """A thin plate 10 x 10 x 0.4 mm (the skin) and a copy (the wall) with top points pushed through the bottom."""
    Vs, Fs = _box(n=8, size=10.0)
    Vs[:, 2] *= 0.04
    W = Vs.copy()
    for (x, y), p in points:
        i = np.flatnonzero((np.abs(Vs[:, 2] - 0.4) < 1e-9) & (np.abs(Vs[:, 0] - x) < 1e-9) & (np.abs(Vs[:, 1] - y) < 1e-9))
        W[i[0]] = p
    return Vs, Fs, W


def test_a_wall_crossing_itself_at_two_places_is_mended_there_only_and_said():
    from meshpipeline.cad.alpha_wrap import mend as MD
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    Vs, Fs, W = _plate_folded(((7.5, 7.5), [7.81, 7.33, -0.2]), ((2.5, 2.5), [2.71, 2.36, -0.2]))
    assert len(wall_crossings(W, Fs)) > 0
    Wm, rec = MD.hold_crossings(W, Fs, Vs, Fs)
    assert rec["rule"] == "WALL-tmp5" and rec["crossing_after"] == 0 and len(wall_crossings(Wm, Fs)) == 0
    assert rec["places"] == 2 and rec["moved_points"] >= 2
    far = np.linalg.norm(Vs[:, :2] - [1.25, 8.75], axis=1) < 1.0     # a corner far from both folds: not touched
    assert np.array_equal(Wm[far], W[far])
    assert MD.words(rec).startswith("At 2 small places the wall would have crossed itself")
    # a wall that does not cross is left as it is
    Wn, rn = MD.hold_crossings(Vs, Fs, Vs, Fs)
    assert rn["crossing_after"] == 0 and np.array_equal(Wn, Vs) and MD.words(rn) == ""


# ------------------------------------------------- WALL-tmp16: what the mend leaves is re-made where it is ----
def _fake_local_mmgs(monkeypatch, seen: list):
    """A stand-in for the re-mesher: the wall back as it was handed (its free points already laid on the plain skin),
    the held triangles noted."""
    from pathlib import Path

    from meshpipeline.cad.alpha_wrap import local as LR
    from meshpipeline.cad.alpha_wrap import remesh as RM
    from meshpipeline.cad.alpha_wrap.remesh import _read_medit_refs, _write_medit

    def run(cmd, cwd, log_name, **k):
        src = Path(cwd) / cmd[cmd.index("-in") + 1]
        V, F, ref = _read_medit_refs(src)
        tok = src.read_text().split()
        i = tok.index("RequiredTriangles")
        seen.append(np.array(tok[i + 2:i + 2 + int(tok[i + 1])], np.int64) - 1)
        assert "-nr" in cmd
        _write_medit(Path(cwd) / cmd[cmd.index("-out") + 1], V, F, ref)
        return 0
    # (WATCH-1: the local re-mesh runs through remesh.run_mmgs, under the progress watch)
    monkeypatch.setattr(RM, "run_mmgs", run)
    return LR


def test_a_crossing_the_mend_leaves_is_re_made_there_only_and_the_edges_said_kept_elsewhere(tmp_path, monkeypatch):
    seen: list = []
    LR = _fake_local_mmgs(monkeypatch, seen)
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    Vs, Fs, W = _plate_folded(((7.5, 7.5), [7.81, 7.33, -0.2]), ((2.5, 2.5), [2.71, 2.36, -0.2]))
    assert len(wall_crossings(W, Fs)) > 0
    W2, F2, _R, rec = LR.remake_round_crossings(W, Fs, (Vs, Fs), tmp_path, hmin=0.1, hmax=2.0, hausd=0.05,
                                                timeout=60.0, exe="fake")
    assert rec["rule"] == "WALL-tmp16" and rec["crossing_after"] == 0 and len(wall_crossings(W2, F2)) == 0
    assert rec["places"] == 2 and rec["rounds"][0]["rings"] == LR.LOCAL_RINGS[0]
    # only the triangles round the two folds were handed over to be re-made; the rest were held as they were
    held = np.zeros(len(Fs), bool)
    held[seen[0]] = True
    assert 0 < (~held).sum() < len(Fs) // 2
    far = np.linalg.norm(Vs[:, :2] - [1.25, 8.75], axis=1) < 1.0
    assert np.array_equal(W2[far], W[far])
    assert LR.words(rec, edges=True).startswith("Your part's sharp edges are kept on the wall except at 2 small spots")
    assert LR.words(rec, edges=False).startswith("At 2 small spots")
    from meshpipeline.cad.alpha_wrap.words import delivered_words
    assert "sharp edges are kept on the wall except at 2 small spots" in delivered_words(
        {"reason": "stl", "local": {**rec, "words": LR.words(rec, edges=True)}})
    # a wall that does not cross is left as it is, nothing said
    Wn, Fn, _Rn, rn = LR.remake_round_crossings(Vs, Fs, (Vs, Fs), tmp_path, hmin=0.1, hmax=2.0, hausd=0.05,
                                                timeout=60.0, exe="fake")
    assert rn["crossing_after"] == 0 and np.array_equal(Wn, Vs) and LR.words(rn, edges=True) == ""


def test_the_wall_stage_re_makes_what_the_mend_leaves_and_delivers_it_said(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import mend as MD
    from meshpipeline.cad.alpha_wrap import stage as ST
    from meshpipeline.cad.alpha_wrap.words import delivered_words
    seen: list = []
    _fake_local_mmgs(monkeypatch, seen)
    Vs, Fs, W = _plate_folded(((7.5, 7.5), [7.81, 7.33, -0.2]))
    monkeypatch.setattr(RM, "remesh", lambda *a, **k: (W.copy(), Fs.copy(), {}))
    # the mend cannot clear it (a fold its moves cannot undo)
    monkeypatch.setattr(MD, "hold_crossings", lambda W_, WF_, *a, **k: (W_, {"rule": "WALL-tmp5", "crossing_after": 3}))
    rec: dict = {"features": {"edge_points": 12}}

    def refuse(why, extra=None, *, by_clock=False):
        raise AssertionError(why)
    ST._clean_wall(rec, tmp_path, Vs, Fs, None, Vs[Fs], np.ones(len(Fs), bool), fl=None, offset=0.01, thin_floor=0.1,
                   ridge_deg=None, step=lambda name, t: t, refuse=refuse, t=0.0, hmax=2.0, hmin=0.1, budget=None,
                   lift_target=False, early=None, timeout_s=600.0, last=False, plain=(Vs, Fs))
    assert rec["local"]["passes"] and rec["local"]["rule"] == "WALL-tmp16" and "slivers" in rec["local"]
    assert rec["gate"]["checks"]["passes"] and "raw_skin" not in (rec.get("remesh") or {})
    assert "sharp edges are kept on the wall except at 1 small spot " in delivered_words({**rec, "reason": "stl"})


def test_sharp_edge_points_are_measured_apart_outside_the_wall_and_in_its_inside_corners():
    from meshpipeline.cad.alpha_wrap.measure import sharp_edge_sides
    from meshpipeline.cad.surface_wrap import SurfaceDistance
    V, F = _box(n=4, size=10.0)
    # two points off the top face: 1 mm above it (an outer edge the wall rounded off), 0.5 mm under it (a corner the
    # wall bridged)
    E = np.array([[5.0, 5.0, 11.0], [5.0, 5.0, 9.5]])
    d, t = SurfaceDistance(V[F], 1.0).query(E)
    rec = sharp_edge_sides(E, d, t, V, F)
    assert rec["outer_points"] == 1 and rec["inside_corner_points"] == 1
    assert rec["outer_p90_mm"] == pytest.approx(1.0) and rec["inside_corner_p90_mm"] == pytest.approx(0.5)
    assert rec["wall_edge_p50_mm"] > 0


def test_a_local_round_with_no_gain_is_tried_wider_from_the_same_wall(tmp_path, monkeypatch):
    seen: list = []
    LR = _fake_local_mmgs(monkeypatch, seen)
    Vs, Fs, W = _plate_folded(((7.5, 7.5), [7.81, 7.33, -0.2]))
    # the plain skin is the folded wall itself: no round can gain, every width is tried once, then it stops - said
    # nowhere (the caller's last rungs stay)
    _W2, _F2, _R, rec = LR.remake_round_crossings(W, Fs, (W, Fs), tmp_path, hmin=0.1, hmax=2.0, hausd=0.05,
                                                  timeout=60.0, exe="fake")
    assert [r["rings"] for r in rec["rounds"]] == list(LR.LOCAL_RINGS)
    assert rec["crossing_after"] == rec["crossing_before"] > 0 and LR.words(rec, edges=True) == ""


# ------------------------------------------------- WALL-tmp6: a failed re-meshing pass never loses the wall ----
def test_a_failed_second_remesh_pass_keeps_the_first_pass_wall(tmp_path, monkeypatch):
    V, F = _box(n=20)
    calls: list[int] = []

    def fake(exe, workdir, V_, F_, ref, sv, bounds, *, hmin, hmax, timeout, ridge=RM.RIDGE_DEG):
        calls.append(len(F_))
        if len(calls) > 1:
            raise RuntimeError("the surface remesh failed (mmgs exit 1)")
        return V_.copy(), F_.copy(), ref.copy()
    monkeypatch.setattr(RM, "_mmgs_refs", fake)
    W, G, rec = RM.remesh(V, F, tmp_path, hmax=2.0, hmin=0.05, thin_floor=0.1, timeout=60.0, target=1000, exe="fake")
    assert len(calls) == 2 and len(G) == len(F)
    assert rec["second_pass_failed"]["rule"] == "WALL-tmp6" and rec["budget_limited"]["second_pass_failed"]
    from meshpipeline.cad.alpha_wrap.words import delivered_words
    said = delivered_words({"reason": "stl", "remesh": rec})
    assert f"The wall kept its first re-meshing pass ({len(F):,} triangles, more than the 1,000 aimed at)" in said


def _clean(tmp_path, monkeypatch, *, last: bool):
    from meshpipeline.cad.alpha_wrap import stage as ST

    def boom(*a, **k):
        raise RuntimeError("the surface remesh failed (mmgs exit 1)")
    monkeypatch.setattr(RM, "remesh", boom)
    V, F = _box(n=6)
    rec: dict = {}

    class Refused(Exception):
        pass

    def refuse(why, extra=None, *, by_clock=False):
        rec["refused"] = why
        raise Refused(why)
    try:
        ST._clean_wall(rec, tmp_path, V, F, None, V[F], np.ones(len(F), bool), fl=None, offset=0.01, thin_floor=0.1,
                       ridge_deg=None, step=lambda name, t: t, refuse=refuse, t=0.0, hmax=2.0, hmin=0.1, budget=None,
                       lift_target=False, early=None, timeout_s=600.0, last=last)
    except Refused:
        pass
    return ST, rec


def test_a_failed_remesh_uses_the_wrapped_skin_itself_as_the_last_rung(tmp_path, monkeypatch):
    ST, rec = _clean(tmp_path, monkeypatch, last=True)
    assert "refused" not in rec and rec["remesh"]["rule"] == "WALL-tmp6" and rec["remesh"]["raw_skin"]
    assert rec["gate"]["checks"]["passes"] and (tmp_path / ST.WALL_FILE).is_file()
    from meshpipeline.cad.alpha_wrap.words import delivered_words
    assert "without its final re-meshing pass" in delivered_words({**rec, "reason": "stl"})
    # with the recovered edges, the failure goes back to the caller (made again without them), marked
    _ST, rec2 = _clean(tmp_path, monkeypatch, last=False)
    assert rec2["refused"] and rec2["remesh_failed"] == rec2["refused"]


# ------------------------------------------------- WALL-tmp7: the first remesh pass aimed at the time's target ----
def test_when_the_time_limits_the_wall_the_first_remesh_pass_is_aimed_at_it(tmp_path, monkeypatch):
    V, F = _box(n=20)
    seen: list[float] = []

    def fake(exe, workdir, V_, F_, ref, sv, bounds, *, hmin, hmax, timeout, ridge=RM.RIDGE_DEG):
        seen.append(float(hmax))
        return V_.copy(), F_.copy(), ref.copy()
    monkeypatch.setattr(RM, "_mmgs_refs", fake)
    W, G, rec = RM.remesh(V, F, tmp_path, hmax=2.0, hmin=0.05, thin_floor=0.1, timeout=60.0,
                          target=RM.WALL_TARGET, fit=130, exe="fake")
    aim = rec["first_pass_aimed"]
    assert aim["rule"] == "WALL-tmp7" and aim["target"] == 100 and aim["estimate"] > 100
    assert seen[0] == pytest.approx(2.0 * aim["scale"], rel=1e-3) and aim["scale"] > 1.0
    from meshpipeline.cad.alpha_wrap.words import delivered_words
    said = delivered_words({"reason": "stl", "remesh": rec})
    assert f"instead of {aim['estimate']:,})" in said and "fit the time and memory this run has" in said
    # the wall target alone (no time limit) leaves the first pass as it was
    seen.clear()
    _W, _G, rec2 = RM.remesh(V, F, tmp_path, hmax=2.0, hmin=0.05, thin_floor=0.1, timeout=60.0,
                             target=RM.WALL_TARGET, exe="fake")
    assert "first_pass_aimed" not in rec2 and seen[0] == pytest.approx(2.0)


def test_a_remeshed_wall_that_cannot_be_gated_clean_falls_to_the_wrapped_skin(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import stage as ST
    V, F = _box(n=6)
    monkeypatch.setattr(RM, "remesh", lambda *a, **k: (V.copy(), F[:-2].copy(), {}))   # an open wall
    rec: dict = {}

    def refuse(why, extra=None, *, by_clock=False):
        raise AssertionError(why)
    ST._clean_wall(rec, tmp_path, V, F, None, V[F], np.ones(len(F), bool), fl=None, offset=0.01, thin_floor=0.1,
                   ridge_deg=None, step=lambda name, t: t, refuse=refuse, t=0.0, hmax=2.0, hmin=0.1, budget=None,
                   lift_target=False, early=None, timeout_s=600.0)
    assert rec["remesh"]["raw_skin"].startswith("the re-meshed wall could not be made clean (")
    assert rec["gate"]["checks"]["passes"] and rec["wall_triangles"] == len(F)


def _folds_left_forever(monkeypatch):
    """A wall whose census always names one needle at one place (no mend can take it): closed, no crossing."""
    from meshpipeline.cad.alpha_wrap import folds as FO
    monkeypatch.setattr(FO, "census", lambda V, F, h=None: {"flat_folds": 0, "needles": 1,
                                                            "fold_spots": [[1.0, 2.0, 3.0]]})


def test_a_wall_left_with_only_a_needle_is_handed_on_placed_and_told(tmp_path, monkeypatch):
    """WALL-join1: one bad spot never ends the run - a closed wall crossing nowhere, with only a needle left after every
    rung, goes on to the fill's fold mend, placed and said; gate.FOLDS_REFUSE = [True] refuses it as before."""
    from meshpipeline.cad.alpha_wrap import stage as ST
    from meshpipeline.cad.alpha_wrap.words import delivered_words
    V, F = _box(n=6)
    monkeypatch.setattr(RM, "remesh", lambda *a, **k: (V.copy(), F.copy(), {}))
    _folds_left_forever(monkeypatch)
    said: list = []

    def refuse(why, extra=None, *, by_clock=False):
        said.append(why)
        raise RuntimeError(why)

    def clean(rec):
        ST._clean_wall(rec, tmp_path, V, F, None, V[F], np.ones(len(F), bool), fl=None, offset=0.01, thin_floor=0.1,
                       ridge_deg=None, step=lambda name, t: t, refuse=refuse, t=0.0, hmax=2.0, hmin=0.1, budget=None,
                       lift_target=False, early=None, timeout_s=600.0)
    rec: dict = {}
    clean(rec)
    fh = rec["folds_handed_on"]
    assert not said and fh["rule"] == "WALL-join1" and fh["needles"] == 1 and fh["places"] == [[1.0, 2.0, 3.0]]
    assert "(1, 2, 3) mm" in fh["words"] and fh["words"] in delivered_words(rec)
    from meshpipeline.cad.alpha_wrap import gate as G
    monkeypatch.setattr(G, "FOLDS_REFUSE", [True])
    with pytest.raises(RuntimeError):
        clean({})
    assert said and "could not be made clean" in said[0]


def test_a_wall_that_crosses_itself_is_never_handed_on_for_folds(monkeypatch):
    """WALL-join1 covers folds and needles only: a crossing, an open edge or a piece facing inward still fails the gate."""
    from meshpipeline.cad.alpha_wrap import gate as G
    V, F = _box(n=4)
    _folds_left_forever(monkeypatch)
    ck = G.checks(V, F)
    assert ck["sound_but_folds"] and not ck["passes"] and G.handed_on(ck)
    assert not G.handed_on({**ck, "crossing_triangles": 3})        # (a stood-in crossing count wins over the flag)
    monkeypatch.setattr(G, "FOLDS_REFUSE", [True])
    assert not G.handed_on(ck)
    ck = G.checks(V, F[:-2])
    assert not ck["sound_but_folds"] and not ck["passes"] and not G.handed_on(ck)


def test_a_remesh_failing_at_the_looser_panel_bound_is_made_again_at_the_plain_one(tmp_path, monkeypatch):
    """WALL-tmp18: the re-mesher stopping at the wrapped skin's looser panel bound is tried once at the plain bound
    (edges kept: not handed back to the caller); only that failing too goes on to the old rungs."""
    from meshpipeline.cad.alpha_wrap import stage as ST
    V, F = _box(n=6)
    shares: list = []

    def remesh(*a, panel_hausd_share=None, **k):
        shares.append(panel_hausd_share)
        if panel_hausd_share:
            raise RuntimeError("the surface remesh failed (mmgs exit 1)")
        return V.copy(), F.copy(), {}
    monkeypatch.setattr(RM, "remesh", remesh)
    rec: dict = {}

    def refuse(why, extra=None, *, by_clock=False):
        raise AssertionError(why)
    ST._clean_wall(rec, tmp_path, V, F, None, V[F], np.ones(len(F), bool), fl=None, offset=0.01, thin_floor=0.1,
                   ridge_deg=None, step=lambda name, t: t, refuse=refuse, t=0.0, hmax=2.0, hmin=0.1, budget=None,
                   lift_target=False, early=None, timeout_s=600.0, last=False)
    assert shares == [RM.WRAP_PANEL_HAUSD_SHARE, None]
    assert rec["panel_tight_retry"]["rule"] == "WALL-tmp18" and "remesh_failed" not in rec
    assert rec["gate"]["checks"]["passes"] and "raw_skin" not in rec["remesh"]


# ------------------------------------------------- WALL-tmp8: past the attempt's share, round 0 still runs ----
def test_round_zero_runs_past_the_attempts_share_with_fewer_layers_when_it_must():
    need = WRP.predict_minutes(1_000_000, 0)
    full = WRP.layers_for_time(1_000_000, 10, need + WRP.TIME_SAFETY_MIN + 1.0)
    assert full["go"] and full["layers_used"] == 10
    m = 1.0
    rnd = WRP.ROUND_MIN * m + WRP.ROUND_MIN2 * m * m
    half = WRP.layers_for_time(1_000_000, 10, need - 0.5 * rnd + WRP.TIME_SAFETY_MIN)
    assert half["go"] and half["layers_used"] == 5 and half["rule"] == "WALL-tmp8"
    none = WRP.layers_for_time(1_000_000, 10, 1.0)
    assert not none["go"] and none["layers_used"] == 0
    said = WRP.delivered({"wrap": {"clock": {"over_share": half}}})["words"]
    assert "more than the hex core's planned share of the time" in said and "with 5 wall layers instead of the 10" in said


def test_the_layer_count_past_the_share_is_planned_and_the_clock_only_takes_planned_steps_down():
    # WALL-tmp21 on WALL-tmp8: the count comes from the PLANNED minutes - the same on a quiet run and a loaded one
    need = WRP.predict_minutes(1_000_000, 0)
    planned = need + WRP.TIME_SAFETY_MIN + 1.0
    for real in (planned, planned + 30.0):
        fit = WRP.layers_for_by_plan(1_000_000, 15, planned, real)
        assert fit["layers_used"] == fit["layers_planned"] == 15 and not fit["by_clock"]
    # ...a run really slower than planned takes halves of the planned count (15 -> 7 -> 3 -> 1), said
    rnd = WRP.ROUND_MIN + WRP.ROUND_MIN2
    slow = WRP.layers_for_by_plan(1_000_000, 15, planned, need - 0.75 * rnd + WRP.TIME_SAFETY_MIN)
    assert slow["by_clock"] and slow["go"] and slow["layers_used"] in (7, 3, 1) and slow["layers_planned"] == 15
    said = WRP.delivered({"wrap": {"clock": {"over_share": slow}}})["words"]
    assert "slower than planned" in said and f"built {slow['layers_used']} layers instead of the 15" in said


# ------------------------------------------------- WALL-tmp9: one retry a wrap size coarser ----
def test_a_wrapped_wall_not_meshed_is_made_once_more_one_size_coarser(tmp_path, monkeypatch):
    import time as _t
    calls: list[dict] = []

    def once(ws, spec, record, **kw):
        calls.append(dict(spec.get("wrap") or {}))
        if len(calls) == 1:
            record["wrap"] = {"alpha_mm": 0.5, "wall_triangles": 400_000, "refused": "no round came out sound"}
            spec["layers"] = 3
            return None
        record["wrap"] = {"alpha_mm": 1.0, "wall_triangles": 100_000}
        return {"route": "P", "mesh_ok": True}
    monkeypatch.setattr(WRP, "_run_once", once)
    spec = {"wrap": {"allowed": True}, "layers": 8}
    record: dict = {}
    kw: dict = {"stage": None, "route": None, "keep": None, "restore": None, "prepare": None, "bashrc": "",
                "share_by": 0.0, "threads": 1, "log_lines": []}
    got = WRP.run(tmp_path, spec, record, deadline=_t.monotonic() + 3600.0, **kw)
    assert got and len(calls) == 2 and calls[1]["alpha_min_mm"] == 1.0 and spec["layers"] == 8
    rc = record["wrap"]["retry_coarser"]
    assert rc["rule"] == "WALL-tmp9" and rc["delivered"] and rc["first"]["refused"] == "no round came out sound"
    assert "the wrap was made one size coarser (gaps up to about 2 mm closed)" in WRP.delivered(record)["words"]
    # WATCH-1: a minute left on the clock does not refuse it - the retry runs (the job's runner owns the job's end)
    calls.clear()
    record = {}
    assert WRP.run(tmp_path, {"wrap": {"allowed": True}}, record, deadline=_t.monotonic() + 60.0, **kw)
    assert len(calls) == 2 and record["wrap"]["retry_coarser"]["tried"] is True


# ------------------------------------------------- WALL-tmp10: the stitch past the machine, fewer layers ----
def test_a_stitch_past_the_machine_is_built_again_with_the_layers_that_fit(tmp_path, monkeypatch):
    from meshpipeline.engines.bodyfit import plan as PL
    from meshpipeline.engines.bodyfit import runner as R
    from meshpipeline.engines.bodyfit.bodyfit_mesh import P_STITCH_FLOOR, P_STITCH_PER_CELL, memory_words
    # 2 M tetrahedra, 1 M wall triangles a layer, 10 layers: 4.7 GB to join; 3.0 GB spare holds 0.9 x 3.0 GB
    room = 3.0e9
    cells = {"tets": 2_000_000, "per_layer": 1_000_000, "layers": 10, "room_bytes": room}
    n = R.stitch_layers(cells)
    assert n == int((0.9 * room - P_STITCH_FLOOR - P_STITCH_PER_CELL * 2e6) / (P_STITCH_PER_CELL * 1e6)) == 4
    assert R.stitch_layers({**cells, "room_bytes": 1.0e9}) == 0
    spec = {"layers": 10, "wall_name": "body"}
    PL.write_spec(tmp_path, spec)
    seen: list[int] = []

    def once(ws, route, spec_, **kw):
        seen.append(int(PL.read_spec(ws)["layers"]))
        if len(seen) == 1:
            return {"route": route, "why": "joining them would need about 4.7 GB", "p_stitch_estimate_gb": 4.7,
                    "p_stitch_room_gb": 3.0, "p_stitch_cells": cells}
        return {"route": route, "mesh_ok": True, "cells": 6_000_000}
    monkeypatch.setattr(R, "_route_once", once)
    got = R._route(tmp_path, "P", spec, bashrc="", deadline=__import__("time").monotonic() + 3600, threads=1)
    assert seen == [10, 4] and got["mesh_ok"] and PL.read_spec(tmp_path)["layers"] == 10
    assert got["memory_fit"]["rule"] == "WALL-tmp10" and got["memory_fit"]["layers_used"] == 4
    w = memory_words(got["memory_fit"])
    assert w.startswith("10 wall layers were planned; they need about ") and w.endswith("so 4 were built.")
    # not even one layer fits: the route's own reason stands, recorded
    seen.clear()
    cells["room_bytes"] = 1.0e9
    got = R._route(tmp_path, "P", spec, bashrc="", deadline=__import__("time").monotonic() + 3600, threads=1)
    assert seen == [10] and "mesh_ok" not in got and got["stitch_fit"]["tried"] is False


# ------------------------------------------------- WALL-tmp11: overlaps in one plane are crossings ----
def _grid(n=6):
    xs = np.linspace(0.0, 10.0, n + 1)
    V = np.array([[x, y, 0.0] for y in xs for x in xs])
    F = []
    for j in range(n):
        for i in range(n):
            a, b, c, d = j * (n + 1) + i, j * (n + 1) + i + 1, (j + 1) * (n + 1) + i + 1, (j + 1) * (n + 1) + i
            F += [[a, b, c], [a, c, d]]
    return V, np.array(F, np.int64)


def test_a_triangle_folded_flat_onto_its_neighbour_is_a_crossing():
    from meshpipeline.cad.alpha_wrap import gate as G
    from meshpipeline.cad.alpha_wrap import mend as MD
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    V, F = _grid()
    assert len(MD.coplanar_overlaps(V, F)) == 0                  # a flat sheet: neighbours only touch
    Vb, Fb = _box(n=6)
    assert len(MD.coplanar_overlaps(Vb, Fb)) == 0                 # a closed box: none either
    assert G.checks(Vb, Fb, several=True)["passes"]
    # one point pulled across the diagonal of its square, in the plane: its triangles now lie over their neighbours
    k = 3 * 7 + 3
    V2 = V.copy()
    V2[k, :2] += [2.2, 2.0]
    assert len(wall_crossings(V2, F)) == 0                        # the segment test cannot see it
    got = MD.coplanar_overlaps(V2, F)
    assert len(got) >= 2 and np.isin(got, np.flatnonzero((F == k).any(axis=1))).any()
    assert len(MD.crossings(V2, F)) == len(got)


# ------------------------------------------------- WALL-tmp12: pieces inside the body are left out ----
def test_a_piece_inside_another_is_left_out_and_said():
    from meshpipeline.cad.alpha_wrap import gate as G
    Vo, Fo = _box(n=4)
    Vi, Fi = _box(n=2)
    c = Vo.mean(axis=0)
    Vi = c + 0.2 * (Vi - Vi.mean(axis=0))
    V = np.vstack([Vo, Vi])
    F = np.vstack([Fo, Fi + len(Vo)])
    ck = G.checks(V, F, several=True)
    assert not ck["passes"] and ck["nested_pieces"] == 1
    W, WF, kept, rec = G.drop_enclosed(V, F)
    assert rec["rule"] == "WALL-tmp12" and rec["pieces_left_out"] == 1 and kept.sum() == len(Fo)
    assert len(W) == len(Vo) and G.checks(W, WF, several=True)["passes"]
    assert G.enclosed_words(rec) == ("1 enclosed piece inside the body was left out of the wall; the flow cannot "
                                     "reach it.")
    # the same inner piece turned inward (a void's skin) is left out as well
    F2 = np.vstack([Fo, Fi[:, ::-1] + len(Vo)])
    _W, _WF, _k, rec2 = G.drop_enclosed(V, F2)
    assert rec2["pieces_left_out"] == 1 and rec2["facing_inward"] == 1


# ------------------------------------------- WALL-tmp18: a wrapped wall is made at the size aimed at, and says so ----
def test_a_wrapped_wall_s_panels_get_a_looser_bound_and_the_record_says_aimed_against_made(monkeypatch, tmp_path):
    """The faceted wrap skin's panel group gets WRAP_PANEL_HAUSD_SHARE of the wall cell as mmgs's bound (the thin
    groups keep theirs); without the share the plain bound stays. Either way the record says the size aimed at
    against the size made, by what set it, beside the plan's wall cell."""
    V, F = _box(n=8, size=40.0)
    seen: list = []

    def fake_mmgs(exe, workdir, V_, F_, ref, sv, bounds, **kw):
        seen.append(list(bounds))
        return np.asarray(V_, float), np.asarray(F_, np.int64)
    monkeypatch.setattr(RM, "_mmgs", fake_mmgs)
    _W, _G, rec = RM.remesh(V, F, tmp_path / "a", hmax=10.0, hmin=0.5, thin_floor=0.1, timeout=60, exe="mmgs",
                            panel_hausd_share=RM.WRAP_PANEL_HAUSD_SHARE)
    assert seen[-1][0] == pytest.approx(0.2 * 10.0) and seen[-1][1] == pytest.approx(10.0 / 20.0 / 2.0)
    assert rec["panel_hausdorff"]["rule"] == "WALL-tmp18" and rec["panel_hausdorff"]["was_mm"] == pytest.approx(0.5)
    sa = rec["size_aim"]
    assert sa["rule"] == "WALL-tmp18" and sa["plan_wall_cell_mm"] == pytest.approx(10.0) and sa["scale"] == 1.0
    # the box's own 5 mm triangles (mean edge 5.69 mm), its faces aimed at the wall cell, its edges finer
    assert sa["made_edge_p50_mm"] == pytest.approx((5.0 + 5.0 + 5.0 * 2 ** 0.5) / 3.0, rel=1e-3)
    assert set(sa["by_reason"]) >= {"panel", "sharp_edge"}
    assert sa["by_reason"]["sharp_edge"]["aimed_p50_mm"] < sa["by_reason"]["panel"]["aimed_p50_mm"] <= 10.0
    _W, _G, rec2 = RM.remesh(V, F, tmp_path / "b", hmax=10.0, hmin=0.5, thin_floor=0.1, timeout=60, exe="mmgs")
    assert seen[-1][0] == pytest.approx(10.0 / 20.0) and "panel_hausdorff" not in rec2 and "size_aim" in rec2


# ------------------------------------------ WALL-tmp19: sharp edges kept except at the spots that would cross ----
def test_a_crossing_spot_takes_the_plain_wall_s_triangles_there_only_and_the_rest_keeps_the_edged_wall():
    from meshpipeline.cad.alpha_wrap import graft as GR
    from meshpipeline.cad.alpha_wrap import mend as MD
    from meshpipeline.cad.alpha_wrap.gate import checks
    # the edged wall: a 10 x 10 x 3 mm plate, one top point pushed through the bottom (a fold); the plain wall: the
    # same plate meshed otherwise, clean
    We, Fe = _box(n=8, size=10.0)
    We[:, 2] *= 0.3
    i = np.flatnonzero((np.abs(We[:, 2] - 3.0) < 1e-9) & (np.abs(We[:, 0] - 7.5) < 1e-9) & (np.abs(We[:, 1] - 7.5) < 1e-9))
    We[i[0]] = [7.81, 7.33, -0.4]
    assert len(MD.crossings(We, Fe)) > 0
    Wp, Fp = _box(n=6, size=10.0)
    Wp[:, 2] *= 0.3
    W, F, rec = GR.graft(We, Fe, Wp, Fp)
    assert rec["rule"] == "WALL-tmp19" and rec["passes"] and rec["places"] == 1 and rec["crossing_after"] == 0
    ck = checks(W, F, several=True)
    assert ck["open_edges"] == 0 and ck["shared_edges"] == 0 and ck["crossing_triangles"] == 0 and ck["pieces"] == 1
    assert abs(ck["volume_mm3"] - 300.0) < 15.0
    # far from the spot the edged wall is untouched
    far = np.linalg.norm(We[:, :2] - [1.25, 1.25], axis=1) < 2.0
    from scipy.spatial import cKDTree
    d, _j = cKDTree(W).query(We[far])
    assert np.all(d < 1e-12)
    assert 0 < rec["plain_area_share"] < 0.5
    assert GR.words(rec).startswith("Your part's sharp edges are kept on the wall except at 1 small spot")
    # a wall that does not cross is handed back as it is
    W2, F2, r2 = GR.graft(Wp, Fp, Wp, Fp)
    assert r2["passes"] and r2["places"] == 0 and np.array_equal(F2, Fp) and GR.words(r2) == ""


def test_the_stitched_wall_keeps_each_triangle_s_patch_and_says_where_the_spots_are():
    from meshpipeline.cad.alpha_wrap import graft as GR
    We, Fe = _box(n=8, size=10.0)
    We[:, 2] *= 0.3
    i = np.flatnonzero((np.abs(We[:, 2] - 3.0) < 1e-9) & (np.abs(We[:, 0] - 7.5) < 1e-9) & (np.abs(We[:, 1] - 7.5) < 1e-9))
    We[i[0]] = [7.81, 7.33, -0.4]
    Wp, Fp = _box(n=6, size=10.0)
    Wp[:, 2] *= 0.3
    W, F, rec = GR.graft(We, Fe, Wp, Fp, labels=np.full(len(Fe), 1), plabels=np.full(len(Fp), 2))
    L = rec["labels"]
    assert len(L) == len(F) and set(np.unique(L)) == {1, 2}
    assert len(rec["spots"]) == 1 and np.linalg.norm(np.asarray(rec["spots"][0]["at_mm"])[:2] - [7.5, 7.5]) < 3.0
    # said without traced edges: the laid surface at the spots
    assert GR.words(rec, edges=False).startswith("At 1 small spot")


def test_a_wrapped_fluid_wall_the_gate_cannot_clean_takes_the_staged_triangles_at_the_spot_only():
    # WALL-tmp19 on the inside wrap's wall (internal flow): never refused for a few spots; patches carried
    from meshpipeline.cad.alpha_wrap.gate import checks
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    W2, WF2 = _box(n=8, size=10.0)
    W2[:, 2] *= 0.3
    i = np.flatnonzero((np.abs(W2[:, 2] - 3.0) < 1e-9) & (np.abs(W2[:, 0] - 7.5) < 1e-9) & (np.abs(W2[:, 1] - 7.5) < 1e-9))
    W2[i[0]] = [7.81, 7.33, -0.4]
    V, F = _box(n=6, size=10.0)
    V[:, 2] *= 0.3
    L = (V[F].mean(axis=1)[:, 0] < 1e-9).astype(np.int64)            # the x = 0 side is the opening
    ck = checks(W2, WF2)
    assert not ck["passes"]
    rec: dict = {"gate": {"checks": ck}}
    W3, WF3, ck3, ref = IM._graft_spots(rec, W2, WF2, np.zeros(len(WF2), np.int64), W2, WF2, ck, V, F, L, tol=0.01)
    assert ck3["passes"] and rec["graft"]["passes"] and rec["graft"]["places"] == 1
    assert len(ref[2]) == len(ref[1]) and "At 1 small spot" in rec["graft"]["words"]


def _strip(xz, ny=6, width=10.0):
    """A wall strip: the polyline xz (x, z) swept along y over `width`, wound so its normals face the flow side (the
    left of the polyline's direction seen from +y)."""
    xz = np.asarray(xz, float)
    ys = np.linspace(0.0, width, ny)
    V = np.array([[x, y, z] for y in ys for x, z in xz])
    n = len(xz)
    F = []
    for j in range(ny - 1):
        for i in range(n - 1):
            a, b, c, d = j * n + i, j * n + i + 1, (j + 1) * n + i, (j + 1) * n + i + 1
            F += [[a, b, c], [b, d, c]]
    return V, np.asarray(F, np.int64)


def test_an_inside_corner_the_wall_cut_across_is_put_back_on_the_corner_line_and_an_outside_edge_is_left():
    from meshpipeline.cad.alpha_wrap import features as FE
    # the file: a floor (z = 0, x up to 5) meeting a wall (x = 5) - an inside corner along x = 5, z = 0
    Vf, Ff = _strip([(0.0, 0.0), (2.5, 0.0), (5.0, 0.0), (5.0, 5.0), (5.0, 10.0)])
    T = Vf[Ff]
    # the made wall: the corner chamfered from (4.5, 0) to (5, 1.5)
    W, WF = _strip([(0.0, 0.0), (2.0, 0.0), (4.5, 0.0), (5.0, 1.5), (5.0, 5.0), (5.0, 10.0)])
    n0 = np.cross(W[WF[:, 1]] - W[WF[:, 0]], W[WF[:, 2]] - W[WF[:, 0]])
    assert (n0[:, 2] >= -1e-9).all()                                # faces the flow (up off the floor, -x off the wall)
    W2, rec = FE.snap_corners(W, WF, T, np.ones(len(T), bool), reach=2.0)
    assert rec["rule"] == "WALL-tmp22" and rec["moved"] == 6 and rec["inside_corner_edges"] >= 6
    moved = np.linalg.norm(W2 - W, axis=1) > 1e-9
    assert np.allclose(W2[moved][:, [0, 2]], [5.0, 0.0], atol=1e-6)   # onto the corner line
    # an outside edge (the same shapes turned over: the corner faces away from the flow) is not touched
    W3, rec3 = FE.snap_corners(W, WF[:, [0, 2, 1]], T, np.ones(len(T), bool), reach=2.0)
    assert rec3["moved"] == 0 and np.array_equal(W3, W)


def test_small_patches_are_searched_whole_together_and_find_the_same_closest_points(monkeypatch):
    # WALL-tmp21: a faceted file's thousands of tiny patches, one search for all of them - the same answer as one
    # distance structure per patch
    from meshpipeline.cad.alpha_wrap import features as FE
    rng = np.random.default_rng(3)
    T = rng.uniform(0, 10, (60, 3, 3))
    lab = np.repeat(np.arange(20), 3)
    lab[-10:] = 19                                                  # one larger patch (12 triangles)
    X = rng.uniform(-2, 12, (500, 3))
    L = rng.integers(0, 20, 500)
    q1, n1 = FE._Patches(T, lab, 1.0).closest(X, L)
    monkeypatch.setattr(FE, "SMALL_PATCH", 0)
    q0, n0 = FE._Patches(T, lab, 1.0).closest(X, L)
    d1, d0 = np.linalg.norm(q1 - X, axis=1), np.linalg.norm(q0 - X, axis=1)
    assert np.allclose(d1, d0, atol=1e-9)


def test_a_spot_whose_cut_is_not_a_disc_is_cut_wider_alone_and_the_other_spots_keep_their_small_cut():
    # WALL-tmp19: two folds on a plate - the first try's cuts are too small for a patch; each place grows on its own,
    # never all of them for one (lab vehicle, 5 Dec: 16 places, every one grown together until none could be cut)
    from meshpipeline.cad.alpha_wrap import graft as GR
    from meshpipeline.cad.alpha_wrap.gate import checks
    We, Fe = _box(n=16, size=20.0)
    We[:, 2] *= 0.3
    top = np.abs(We[:, 2] - 6.0) < 1e-9
    for x, y, push in ((3.75, 3.75, [3.9, 3.6, -0.4]), (16.25, 16.25, [16.4, 16.1, -0.4])):
        i = np.flatnonzero(top & (np.abs(We[:, 0] - x) < 1e-9) & (np.abs(We[:, 1] - y) < 1e-9))
        We[i[0]] = push
    Wp, Fp = _box(n=10, size=20.0)
    Wp[:, 2] *= 0.3
    W, F, rec = GR.graft(We, Fe, Wp, Fp)
    assert rec["passes"] and rec["places"] == 2 and len(rec["spots"]) == 2
    assert checks(W, F, several=True)["passes"]
    # a try that named pieces not discs grew only those places
    named = [s for s in rec["tries"] if s.get("not_disc")]
    assert all(s["not_disc"] <= 2 for s in named)
    assert rec["plain_area_share"] < 0.25


def test_the_mend_starts_no_round_past_its_share_of_the_stage_s_time():
    # WALL-tmp21: the mend keeps to the seconds it is given (lab b001_012: 90 s a mend, twice, past the run's time)
    from meshpipeline.cad.alpha_wrap import mend as MD
    We, Fe = _box(n=8, size=10.0)
    We[:, 2] *= 0.3
    i = np.flatnonzero((np.abs(We[:, 2] - 3.0) < 1e-9) & (np.abs(We[:, 0] - 7.5) < 1e-9) & (np.abs(We[:, 1] - 7.5) < 1e-9))
    We[i[0]] = [7.81, 7.33, -0.4]
    _W, rec = MD.hold_crossings(We, Fe, We, Fe, seconds=0.0)
    assert rec.get("stopped_for_time") and rec["rounds"] == [] and rec["crossing_after"] == rec["crossing_before"] > 0


def test_a_laid_skin_that_still_crosses_itself_gives_way_to_the_wrapped_surface_never_a_stop(tmp_path, monkeypatch):
    # WALL-tmp23: the re-mesh fails, the laid skin itself crosses itself and nothing mends it - the wrapped surface (which
    # never crosses itself) is the wall, said (lab b001_012, 5 Dec: refused with 1,807 crossing triangles)
    from meshpipeline.cad.alpha_wrap import features as FE
    from meshpipeline.cad.alpha_wrap import graft as GR
    from meshpipeline.cad.alpha_wrap import mend as MD
    from meshpipeline.cad.alpha_wrap import project as PJ
    from meshpipeline.cad.alpha_wrap import remesh as RM
    from meshpipeline.cad.alpha_wrap import stage as ST
    from meshpipeline.cad.alpha_wrap import wrap as WR
    from meshpipeline.cad.alpha_wrap.gate import checks
    from meshpipeline.cad.alpha_wrap.mesh_ops import read_wall, write_stl
    from meshpipeline.cad.alpha_wrap.words import delivered_words

    V, F = _box(n=4, size=40.0)
    write_stl(tmp_path / "input.stl", V[F][: len(F) - 1].reshape(-1, 3) / 1000.0, np.arange(3 * (len(F) - 1)).reshape(-1, 3))

    def fake_wrap(soup, workdir, diag, *, timeout, alpha=None, **_k):
        a, off = WR.sizes(diag)
        Vw, Fw = _box(n=4, size=40.0 + 2 * off)
        return WR.Wrapped(Vw - off, Fw, a, off, {"rule": WR.RULE})

    def crossing_lay(Ws, WsF, T, wet, offset, **_k):
        Vp = np.asarray(Ws, float).copy()
        top = np.flatnonzero(Vp[:, 2] > Vp[:, 2].max() - 1e-9)
        mid = top[np.argmin(np.linalg.norm(Vp[top, :2] - Vp[top, :2].mean(axis=0), axis=1))]
        lo, span = Vp.min(axis=0), np.ptp(Vp, axis=0)
        Vp[mid] = [lo[0] + 0.14 * span[0], lo[1] + 0.12 * span[1], lo[2] - 0.5 * span[2]]   # pushed through the bottom
        return Vp, {"moved": 1}

    def no_remesh(*_a, **_k):
        raise RuntimeError("the surface remesh failed (mmgs exit 1)")
    monkeypatch.setattr(WR, "wrap_outside", fake_wrap)
    monkeypatch.setattr(PJ, "project_back", crossing_lay)
    monkeypatch.setattr(RM, "remesh", no_remesh)
    monkeypatch.setattr(FE, "recover", lambda Vp, F_, *_a, **_k: (Vp, F_, np.arange(len(F_)),
                                                                  {"rule": FE.RULE, "edge_points": 0}))
    monkeypatch.setattr(MD, "hold_crossings", lambda W, WF, *_a, **_k: (W, {"rule": MD.RULE, "crossing_after": 1}))
    monkeypatch.setattr(GR, "graft", lambda W, WF, *_a, **_k: (W, WF, {"rule": GR.RULE, "passes": False}))
    out = ST.run_wrap_wall(tmp_path / "input.stl", tmp_path / "wrap", hmax_mm=8.0, hmin_mm=0.5, timeout_s=600,
                           reason="stl", log=lambda _s: None)
    assert not out.get("refused") and out["wrapped_wall"]["rule"] == "WALL-tmp23"
    assert out["wrapped_wall"]["laid_skin_crossing"] > 0
    W, WF = read_wall(tmp_path / "wrap" / ST.WALL_FILE)
    assert checks(W, WF, several=True)["passes"]
    assert "it is the wrapped surface itself" in delivered_words(out)


@pytest.mark.parametrize("cells", [800_000, 2_000_000, 15_916_867, 60_000_000])
def test_the_walls_memory_aim_is_a_number_of_the_plan_not_of_the_box(monkeypatch, cells):
    # WALL-tmp33: the room the wall's aim plans by is the usable memory of the machine the product gives a plan of its
    # cells (mesh_machine.route_cells' choice), whatever box it runs on and whatever is in use there
    from meshpipeline.contracts import mesh_machine as MM
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    from meshpipeline.sandbox import liveness as LV
    spec = {"estimated_cells": cells}
    rooms = set()
    for used, limit in ((0.2e9, 14 * 1024 ** 3), (3.5e9, 14 * 1024 ** 3), (10.3e9, 62 * 1024 ** 3), (1e9, 1024 ** 4)):
        monkeypatch.setattr(LV, "memory_in_use", lambda used=used, limit=limit: (int(used), limit))
        rooms.add(BM._memory_plan_room(spec))
    assert len(rooms) == 1
    d = MM.for_time(MM.for_cells(cells), planned_s=None, wall_s=0.0, cells=cells)
    small = cells <= MM.normal_cells() and cells < MM.SPEED_CELLS
    m = None if small or d.get("where") != "gce" else MM._by_name(d["machine"])
    assert rooms == {MM.usable_gib(m) * 1024 ** 3 - BM.PLAN_SELF_BYTES}
    if cells == 15_916_867:
        # b001_002's plan: the speed machine (128 GiB, 115 usable)
        assert m is not None and m.name == MM.SPEED_MACHINE_NAME


def test_the_first_wrap_reads_its_faces_from_two_probes_and_prices_by_the_larger(tmp_path, monkeypatch):
    # WALL-tmp21: a detailed part makes faces faster than alpha^-2 at coarse sizes - the half-size probe's count is
    # read too, and the larger faces-per-area prices the first wrap (counts only: the same reading on any machine)
    from meshpipeline.cad.alpha_wrap import wrap as WR
    calls: list = []

    def fake(soup, out, alpha, offset, *, timeout, exe=None, **_k):
        calls.append(alpha)
        return {"ok": True, "faces": int(1e6 * alpha ** -2.5), "seconds": 1.0}
    monkeypatch.setattr(WR, "run_alphawrap", fake)
    monkeypatch.setattr(WR, "hollow_share", lambda V, F, off: {"hollow": False, "share_under_limit": 0.0})
    from meshpipeline.cad.alpha_wrap import mesh_ops as MO
    V, F = _box(n=4, size=100.0)
    monkeypatch.setattr(MO, "read_wall", lambda p: (V, F))
    a, rec = WR.first_size(tmp_path / "s.stl", tmp_path, 1000.0, 2.0e5, seconds=200.0, soup_triangles=100_000)
    ap = WR.PROBE_ALPHAS * WR.sizes(1000.0)[0]
    assert calls == [ap, ap / 2.0]
    pr = rec["probe"]
    assert pr["half_faces"] > 4 * pr["faces"] and pr["half_faces_per_area"] > pr["faces_per_area"]
    want = WR.FACES_MARGIN * pr["half_faces_per_area"] * 2.0e5 / WR.sizes(1000.0)[0] ** 2
    assert rec["faces_predicted"] == pytest.approx(want, rel=1e-3)


# ------------------------------------------------- WALL-tmp24: seams narrower than a wall cell bridged ----
def _groove(width: float, depth: float = 2.0, step: float = 0.1):
    """A flat skin (normals +z) with a groove `width` wide and `depth` deep along y, its walls facing each other."""
    w = 0.5 * width
    corners = [(-3.0, 0.0), (-w, 0.0), (-w, -depth), (w, -depth), (w, 0.0), (3.0, 0.0)]
    prof: list = [corners[0]]
    for (x0, z0), (x1, z1) in zip(corners[:-1], corners[1:]):
        n = max(1, int(np.ceil(np.hypot(x1 - x0, z1 - z0) / step)))
        prof += [(x0 + (x1 - x0) * k / n, z0 + (z1 - z0) * k / n) for k in range(1, n + 1)]
    ys = np.linspace(0.0, 4.0, 41)
    V = np.array([(x, y, z) for y in ys for (x, z) in prof], float)
    m = len(prof)
    F = []
    for j in range(len(ys) - 1):
        for i in range(m - 1):
            a, b, c, d = j * m + i, j * m + i + 1, (j + 1) * m + i, (j + 1) * m + i + 1
            F += [(a, b, c), (b, d, c)]
    return V, np.array(F, np.int64)


def test_a_seam_narrower_than_the_bridge_width_is_found_from_the_skin_alone():
    from meshpipeline.cad.alpha_wrap import project as PJ
    V, F = _groove(0.25)
    inner = (np.abs(V[:, 1] - 2.0) < 1.5)           # away from the strip's open ends
    walls = inner & (np.abs(np.abs(V[:, 0]) - 0.125) < 1e-9) & (V[:, 2] < -0.2) & (V[:, 2] > -1.8)
    flats = inner & (np.abs(V[:, 0]) > 1.0)
    nar = PJ.narrow_gap_points(V, F, 0.5)
    assert nar[walls].all() and not nar[flats].any()
    # ...a gap wider than the width is the part's own and stays laid
    V2, F2 = _groove(1.2)
    walls2 = (np.abs(V2[:, 1] - 2.0) < 1.5) & (np.abs(np.abs(V2[:, 0]) - 0.6) < 1e-9) & (V2[:, 2] < -0.2)
    assert not PJ.narrow_gap_points(V2, F2, 0.5)[walls2].any()
    # the record and the words: the width and the places
    rec = PJ._bridged_record(F, nar, 0.5)
    assert rec["rule"] == "WALL-tmp24" and rec["points"] == int(nar.sum()) and rec["places"] >= 1
    said = PJ.bridged_words(rec)
    assert "Seams narrower than 0.5 mm were bridged over" in said
    assert PJ.bridged_words({"points": 0}) == ""
    from meshpipeline.cad.alpha_wrap.words import delivered_words
    assert "bridged over" in delivered_words({"reason": "not_closed", "projection": {"bridged": rec}})


def _vee(mouth: float, depth: float = 2.0, step: float = 0.05):
    """A flat skin (normals +z) with a V-shaped seam `mouth` wide closing to zero `depth` down, along y."""
    w = 0.5 * mouth
    corners = [(-3.0, 0.0), (-w, 0.0), (0.0, -depth), (w, 0.0), (3.0, 0.0)]
    prof: list = [corners[0]]
    for (x0, z0), (x1, z1) in zip(corners[:-1], corners[1:]):
        n = max(1, int(np.ceil(np.hypot(x1 - x0, z1 - z0) / step)))
        prof += [(x0 + (x1 - x0) * k / n, z0 + (z1 - z0) * k / n) for k in range(1, n + 1)]
    ys = np.linspace(0.0, 4.0, 41)
    V = np.array([(x, y, z) for y in ys for (x, z) in prof], float)
    m = len(prof)
    F = []
    for j in range(len(ys) - 1):
        for i in range(m - 1):
            a, b, c, d = j * m + i, j * m + i + 1, (j + 1) * m + i, (j + 1) * m + i + 1
            F += [(a, b, c), (b, d, c)]
    return V, np.array(F, np.int64)


def test_a_seam_closing_to_zero_like_a_wedge_is_bridged_to_its_root_and_a_wide_vee_is_not():
    """WALL-tmp24: a narrow wedge (mouth 0.25 mm, 2 mm deep) is found along its walls AND at its root, where the walls
    meet and none faces the other; a 90 degree V 4 mm wide stays laid, its root included."""
    from meshpipeline.cad.alpha_wrap import project as PJ
    V, F = _vee(0.25)
    inner = np.abs(V[:, 1] - 2.0) < 1.5
    root = inner & (np.abs(V[:, 0]) < 1e-9) & (V[:, 2] < -1.99)
    walls = inner & (V[:, 2] < -0.2) & (V[:, 2] > -1.99)
    assert root.sum() > 10 and walls.sum() > 100
    nar = PJ.narrow_gap_points(V, F, 0.5)
    assert nar[root].all() and nar[walls].all()
    assert not nar[inner & (np.abs(V[:, 0]) > 1.0)].any()
    # (the root's normal points straight out of the wedge: no wall faces it, it is found through the walls)
    assert np.all(PJ._vertex_normals(V, F)[root][:, 2] > 0.99)
    V2, F2 = _vee(4.0)
    inner2 = np.abs(V2[:, 1] - 2.0) < 1.5
    assert not PJ.narrow_gap_points(V2, F2, 0.5)[inner2].any()


def _saddle_block(n: int = 20):
    """A closed block over [-1, 1]^2: its top flat at z = 2, its bottom the saddle z = x^2 - y^2, which crosses the
    floor z = 0 along the two lines x = +-y - a contact that touches itself at the middle."""
    xs = np.linspace(-1.0, 1.0, n + 1)
    X, Y = np.meshgrid(xs, xs, indexing="ij")
    m = (n + 1) ** 2
    bot = np.c_[X.ravel(), Y.ravel(), (X ** 2 - Y ** 2).ravel()]
    top = np.c_[X.ravel(), Y.ravel(), np.full(m, 2.0)]
    V = np.vstack([bot, top])
    F = []
    for i in range(n):
        for j in range(n):
            a, b, c, d = i * (n + 1) + j, (i + 1) * (n + 1) + j, (i + 1) * (n + 1) + j + 1, i * (n + 1) + j + 1
            F += [(a, c, b), (a, d, c)]                         # the bottom, facing down
            F += [(a + m, b + m, c + m), (a + m, c + m, d + m)]  # the top, facing up
    ring = ([i * (n + 1) for i in range(n + 1)] + [n * (n + 1) + j for j in range(1, n + 1)]
            + [i * (n + 1) + n for i in range(n - 1, -1, -1)] + list(range(n - 1, 0, -1)))
    for k in range(len(ring)):
        p, q = ring[k], ring[(k + 1) % len(ring)]
        F += [(p, q, q + m), (p, q + m, p + m)]
    F = np.array(F, np.int64)
    X0 = V - V.mean(axis=0)
    vol = np.einsum("ij,ij->i", X0[F[:, 0]], np.cross(X0[F[:, 1]], X0[F[:, 2]])).sum()
    if vol < 0:
        F = F[:, ::-1].copy()
    return V, F


def test_a_contact_that_touches_itself_is_cut_a_little_higher_and_set_down_on_the_floor():
    """WALL-tmp26: the saddle block's contact crosses itself at the middle - the cut at the floor is not simple loops;
    the cut a hundredth of the wall cell higher is, and the wall's rim goes back down onto the floor at the end."""
    from meshpipeline.cad.alpha_wrap import floor_cut as FC
    from meshpipeline.engines.bodyfit.hexcore_band import boundary_edges
    V, F = _saddle_block()
    fl = FC.Floor(2, 0.0, 1)
    Vk, Fk, _p = FC.cut(V, F, fl, tol=1e-9)
    with pytest.raises(FC.FloorCutRefused):
        FC.cap(Vk, Fk, fl, h=1.0)
    used, (Vs, Fs, par), (Wc, WcF, lab), pockets, crec = FC.cut_and_cap(V, F, V, F, fl, h=1.0, tol=1e-9)
    assert used.at == pytest.approx(0.01) and crec["lifted_mm"] == pytest.approx(0.01)
    assert crec["contact_rule"] == "WALL-tmp26" and len(crec["lift_tries"]) == 1
    assert crec["contact_loops"] >= 1 and (lab == FC.CAP).any() and not pockets
    assert len(Fs) == len(par) and fl.height(Vs).min() >= 0.01 - 1e-12
    W, WF, orec = FC.open_wall(Wc, WcF, lab, used)
    W2 = FC.put_down(W, WF, used, fl)
    rim = np.unique(boundary_edges(WF).ravel())
    assert np.all(W2[rim, 2] == 0.0)
    off = np.setdiff1d(np.arange(len(W2)), rim)
    assert np.array_equal(W2[off], W[off]) and fl.height(W2[off]).min() > 0.0
    said = FC.words({**crec, "contact": FC.summary(W2, WF, fl, hmax=1.0)})
    assert "was cut 0.01 mm above the floor and set down on it" in said


def test_a_wall_whose_rim_touches_itself_after_its_clean_up_is_split_there_not_stopped():
    """WALL-tmp26: the saddle block cut at the floor and left open has its rim touch itself at the middle; the wall's
    check splits that point into one per piece of wall, moved apart in the floor, and goes on."""
    from meshpipeline.cad.alpha_wrap import floor_cut as FC
    V, F = _saddle_block()
    fl = FC.Floor(2, 0.0, 1)
    Vk, Fk, _p = FC.cut(V, F, fl, tol=1e-9)
    with pytest.raises(ValueError):
        FC.rim_loops(Fk)
    W, WF, n = FC.split_pinches(Vk, Fk, fl)
    assert n == 1 and len(W) == len(Vk) + 1
    loops = FC.rim_loops(WF)
    assert len(loops) >= 1
    rim = np.unique(np.concatenate(loops))
    assert np.all(W[rim, 2] == 0.0)
    mid = np.flatnonzero(np.linalg.norm(Vk, axis=1) < 1e-12)
    assert len(mid) == 1
    moved = W[[int(mid[0]), len(W) - 1]]
    assert np.linalg.norm(moved[0] - moved[1]) > 0.01
    W2, WF2, orec = FC.open_wall(Vk, Fk, np.zeros(len(Fk), np.int64), fl)
    assert orec["pinches_split"] == 1 and orec["contact_rule"] == "WALL-tmp26" and orec["contact_loops"] >= 1
    said = FC.words({**orec, "contact": FC.summary(W2, WF2, fl, hmax=1.0)})
    assert "At 1 point where pieces of the wall met on the floor, each piece was given its own point." in said


def test_the_wrap_stage_is_not_killed_before_its_own_last_steps(monkeypatch):
    """WALL-tmp21: the stage's kill sits past its stop by what it still owes (the coarsest wrap's LAST_WRAP_S, a remesh
    and a gate at their floors, the grace) when the run's end allows; never past the run's end; never under the old
    two minutes."""
    from meshpipeline.cad.alpha_wrap import stage as ST
    from meshpipeline.cad.alpha_wrap import wrap as WR
    from meshpipeline.engines.bodyfit import wrapped_run as WRP
    # WATCH-1: under the progress watch the stage runs to the run's own end
    assert WRP.stage_kill_seconds(720.0, 3600.0) == pytest.approx(3600.0)
    assert WRP.stage_kill_seconds(720.0, 600.0) == pytest.approx(720.0 + WRP.STAGE_KILL_GRACE_S)
    monkeypatch.setattr(WR, "WATCHED", [False])
    owed = WR.LAST_WRAP_S + ST.REMESH_MIN_S + ST.GATE_MIN_S + WRP.STAGE_KILL_GRACE_S
    assert WRP.stage_kill_seconds(720.0, 3600.0) == pytest.approx(720.0 + owed)
    assert WRP.stage_kill_seconds(720.0, 1000.0) == pytest.approx(1000.0 - WRP.STAGE_KILL_GRACE_S)
    assert WRP.stage_kill_seconds(720.0, 600.0) == pytest.approx(720.0 + WRP.STAGE_KILL_GRACE_S)


def test_the_wrap_program_runs_under_the_progress_watch_and_its_answer_is_read(tmp_path):
    """WATCH-1: the wrap program runs with no clock - under the progress watch - and its last JSON line is read."""
    import stat

    from meshpipeline.cad.alpha_wrap import wrap as WR
    exe = tmp_path / "fakewrap.sh"
    lines = ["#!/bin/sh", "echo working", 'echo solid > "$2"', "echo '{\"faces\": 12, \"seconds\": 0.1}'"]
    exe.write_text(chr(10).join(lines) + chr(10))
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    r = WR.run_alphawrap(tmp_path / "s.stl", tmp_path / "o.stl", 1.0, 0.1, timeout=-55.0, exe=str(exe))
    assert r["ok"] and r["faces"] == 12 and not r.get("by_clock") and not r.get("stuck")


def test_a_wrap_size_the_watch_finds_stuck_takes_the_next_planned_coarser_size_and_is_said(tmp_path, monkeypatch):
    """WATCH-1: a size the progress watch stopped (stalled) fails alone; the next planned size (TRIP_STEP) runs with
    no clock; the watch's sentence is said; nothing is read off a clock."""
    from meshpipeline.cad.alpha_wrap import mesh_ops as MO
    from meshpipeline.cad.alpha_wrap import wrap as WR
    calls: list = []
    said = "The wrap at 1 mm made no progress for 94 minutes, so the next coarser wrap size was used."

    def fake(soup, out, alpha, offset, *, timeout, exe=None, **_k):
        calls.append(alpha)
        if len(calls) == 1:
            return {"ok": False, "stuck": True, "by_clock": False, "why": said, "watch": {"words": said}}
        return {"ok": True, "faces": 100, "seconds": 10.0}
    monkeypatch.setattr(WR, "run_alphawrap", fake)
    V, F = _box(n=4, size=100.0)
    monkeypatch.setattr(MO, "read_wall", lambda p: (V, F))
    monkeypatch.setattr(WR, "hollow_share", lambda V_, F_, off: {"hollow": False, "share_under_limit": 0.0})
    w = WR.wrap_outside(tmp_path / "s.stl", tmp_path, 1000.0, timeout=1.0)
    assert calls[1] == pytest.approx(calls[0] * WR.TRIP_STEP)
    assert w.record["steps"][0]["stuck"] and w.record["coarser_for_stuck"] == [{"words": said}]
    assert not w.record.get("coarser_for_time")
    from meshpipeline.cad.alpha_wrap.words import delivered_words
    assert said in delivered_words({"wrap": w.record, "watch_words": [said], "reason": "not_closed"})


def test_what_the_flow_reaches_has_one_home_and_one_width():
    # WALL-tmp12 moved to cad/alpha_wrap/enclosed.py (the gate names it as before); the width that decides reach for a
    # wrapped wall is the wrap's sealed gap - the smallest-gap step's when it held finer
    from meshpipeline.cad.alpha_wrap import enclosed as EN
    from meshpipeline.cad.alpha_wrap import gate as G
    assert G.drop_enclosed is EN.drop_enclosed and G.nested_pieces is EN.nested_pieces
    assert EN.sealed_width_mm({"sealed_gap_mm": 4.0}) == 4.0
    assert EN.sealed_width_mm({"sealed_gap_mm": 4.0, "gap": {"sealed_gap_mm": 2.5}}) == 2.5
    assert EN.sealed_width_mm(None) is None and EN.sealed_width_mm({}) is None
