"""INT-tmp10 (route iB reuses the fill probe's mesh), INT-tmp11 (the ladder after a sound mesh, and the plan held to
the time the job has) and INT-tmp26 (the internal plan's cell ceiling and its estimate), on synthetic inputs."""
from __future__ import annotations

import json
import os

import numpy as np
import pytest
from tests.unit.engines.test_bodyfit_internal import _field, _internal_case, _ok

from meshpipeline.engines.bodyfit import internal_plan as IP

# ---------------------------------------------------------------- INT-tmp10: the probe's mesh stands for iB's fill

def _wall(ws, text="wall"):
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    (ws / IM.SURFACE_MSH).write_text(text)


def test_route_ib_takes_the_probes_mesh_built_on_the_same_wall(tmp_path):
    from meshpipeline.engines.bodyfit import internal_run as IR
    _wall(tmp_path)
    (tmp_path / IR.PROBE_MSH).write_text("tets")
    (tmp_path / IR.PROBE_KEPT).write_text(json.dumps({"wall": IR._wall_stamp(tmp_path), "rec": {"cells": 7, "algo3d": 10}}))
    rec = IR.probe_mesh_for_b(tmp_path)
    assert rec == {"cells": 7, "algo3d": 10, "reused_probe": IR.RULE_PROBE_REUSE}
    assert (tmp_path / "bodyfit_iB.msh").read_text() == "tets"
    assert not (tmp_path / IR.PROBE_MSH).exists() and not (tmp_path / IR.PROBE_KEPT).exists()
    assert IR.probe_mesh_for_b(tmp_path) is None                     # once only


def test_a_wall_changed_since_the_probe_builds_ib_again(tmp_path):
    from meshpipeline.engines.bodyfit import internal_run as IR
    _wall(tmp_path)
    (tmp_path / IR.PROBE_MSH).write_text("tets")
    (tmp_path / IR.PROBE_KEPT).write_text(json.dumps({"wall": IR._wall_stamp(tmp_path), "rec": {}}))
    _wall(tmp_path, "a finer wall, written again")
    st = os.stat(tmp_path / "bodyfit_isurface.msh")
    os.utime(tmp_path / "bodyfit_isurface.msh", ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
    assert IR.probe_mesh_for_b(tmp_path) is None and not (tmp_path / "bodyfit_iB.msh").exists()


def test_the_probe_keeps_its_mesh_for_ib(tmp_path, monkeypatch):
    from meshpipeline.engines.bodyfit import internal_run as IR
    _wall(tmp_path)

    def stage(ws, name, **kw):
        assert name == "iBprobe"
        (ws / "bodyfit_iB.msh").write_text("tets")
        return 0, {"algo3d": IR.HXT_ALGO, "cells": 3}
    monkeypatch.setattr(IR, "_stage", stage)
    out = IR.fill_probe(tmp_path, deadline=1e12, threads=1)
    assert out["ok"] and out["hxt"] and (tmp_path / IR.PROBE_MSH).exists()
    assert IR.probe_mesh_for_b(tmp_path)["cells"] == 3


# ---------------------------------------------------------------- INT-tmp11: the ladder after a sound mesh

def test_a_sound_layer_route_is_followed_by_ib_only(tmp_path, monkeypatch):
    IR, started, spec = _internal_case(tmp_path, monkeypatch, {"iP": _ok(failed=1), "iP1": _ok(), "iA": _ok(),
                                                               "iB": _ok(failed=1)})
    out = IR.run(tmp_path, spec, timeout=3600, bashrc="")
    assert started == ["iP", "iB"]
    assert out["bodyfit"]["pick"]["route"] in ("iP", "iB")


def test_a_failed_layer_route_tries_ib_then_ia(tmp_path, monkeypatch):
    IR, started, spec = _internal_case(tmp_path, monkeypatch, {"iP": {"why": "stack stopped"},
                                                               "iP1": {"why": "stack stopped"}, "iA": _ok(),
                                                               "iB": _ok(failed=2)})
    out = IR.run(tmp_path, spec, timeout=3600, bashrc="")
    assert started == ["iP", "iP1", "iB", "iA"] and out["bodyfit"]["pick"]["route"] == "iA"


def test_a_later_route_starts_only_when_its_expected_time_fits(tmp_path, monkeypatch):
    # a 10-second job, iP sound but missing a check: iB is expected to take the probe's 20 s - it is not started, and
    # the run says so with the numbers
    IR, started, spec = _internal_case(tmp_path, monkeypatch, {"iP": _ok(failed=1), "iP1": _ok(), "iA": _ok(),
                                                               "iB": _ok()}, time_budget_s=10.0,
                                       probe={"ok": True, "hxt": True, "seconds": 20.0})
    out = IR.run(tmp_path, spec, timeout=3600, bashrc="")
    assert started == ["iP"] and out["bodyfit"]["pick"]["route"] == "iP"
    skipped = [r for r in out["bodyfit"]["routes"] if r["route"] == "iB"]
    assert skipped and skipped[0]["rule"] == IR.RULE_LADDER and "about 20 s expected" in skipped[0]["why"]


def test_with_no_sound_mesh_a_later_route_starts_on_the_old_minimum(tmp_path, monkeypatch):
    # nothing sound yet: the route is the run's only chance, so the expected time does not hold it back
    IR, started, spec = _internal_case(tmp_path, monkeypatch, {"iP": {"why": "stack stopped"},
                                                               "iP1": {"why": "stack stopped"}, "iA": _ok(),
                                                               "iB": _ok()}, time_budget_s=10.0,
                                       probe={"ok": True, "hxt": True, "seconds": 20.0})
    out = IR.run(tmp_path, spec, timeout=3600, bashrc="")
    assert started[:3] == ["iP", "iP1", "iB"] and out["rc"] == 0


# ---------------------------------------------------------------- INT-tmp30: the ladder fits its time

def _slow_first_route(seconds):
    import time as _t

    def run():
        _t.sleep(seconds)
        return {"why": "stopped at its time limit", "stopped": "time"}
    return run


def test_with_no_sound_mesh_a_route_measured_to_be_quick_starts_under_the_fixed_floor(tmp_path, monkeypatch):
    # 027: the floor said 120 s, 13 s were left, iB was measured at 4 s: it starts
    IR, started, spec = _internal_case(tmp_path, monkeypatch, {"iP": {"why": "stack stopped"},
                                                               "iP1": {"why": "stack stopped"}, "iA": _ok(),
                                                               "iB": _ok()}, time_budget_s=10.0,
                                       probe={"ok": True, "hxt": True, "seconds": 0.5})
    from meshpipeline.engines.bodyfit import runner as R
    monkeypatch.setattr(R, "B_MIN_SECONDS", 1000.0)          # the floor alone would skip every route
    out = IR.run(tmp_path, spec, timeout=3600, bashrc="")
    assert "iB" in started and out["rc"] == 0


def test_ib_with_its_fill_built_runs_to_the_second_share_when_the_first_is_spent(tmp_path, monkeypatch):
    # 001: iP took the first share to its end; iB's fill is the probe's, kept - it runs within the second share
    IR, started, spec = _internal_case(tmp_path, monkeypatch, {"iP": _slow_first_route(0.5),
                                                               "iP1": {"why": "stack stopped"}, "iA": _ok(),
                                                               "iB": _ok()}, time_budget_s=1.2,
                                       probe={"ok": True, "hxt": True, "seconds": 0.05})
    from meshpipeline.engines.bodyfit import runner as R
    monkeypatch.setattr(R, "ROUTES_SHARE", 0.35)
    (tmp_path / IR.PROBE_KEPT).write_text("{}")             # the probe's fill kept for iB
    out = IR.run(tmp_path, spec, timeout=3600, bashrc="")
    assert started[0] == "iP" and "iB" in started
    assert out["bodyfit"]["pick"]["route"] == "iB"


def test_without_a_kept_fill_ib_keeps_to_the_first_share(tmp_path, monkeypatch):
    IR, started, spec = _internal_case(tmp_path, monkeypatch, {"iP": _slow_first_route(0.5),
                                                               "iP1": {"why": "stack stopped"}, "iA": _ok(),
                                                               "iB": _ok()}, time_budget_s=1.2,
                                       probe={"ok": True, "hxt": True, "seconds": 0.05})
    out = IR.run(tmp_path, spec, timeout=3600, bashrc="")
    assert "iB" not in started
    skipped = [r for r in out["bodyfit"]["routes"] if r["route"] == "iB"]
    assert skipped and "not started" in skipped[0]["why"]


# ---------------------------------------------------------------- INT-tmp31: a cover lead under a point is a tie

def test_a_cover_lead_under_a_point_keeps_the_earlier_route():
    from meshpipeline.engines.bodyfit import plan as P
    p, b = _ok(failed=1, full=99.43), _ok(failed=1, full=99.46)
    assert P.pick(None, b, None, {**p, "route": "P"})[0] == "P"
    # a real lead still wins
    assert P.pick(None, _ok(failed=1, full=99.5), None, {**_ok(failed=1, full=97.0), "route": "P"})[0] == "B"
    # and a clean mesh is never set behind by it
    assert P.pick(None, _ok(full=99.0), None, {**_ok(failed=1, full=99.4), "route": "P"})[0] == "B"


def test_later_route_seconds_come_from_this_runs_own_times():
    from meshpipeline.engines.bodyfit import internal_run as IR
    assert IR.later_route_seconds("iB", probe_s=200.0, p_s=600.0) == pytest.approx(IR.B_AFTER_PROBE * 200.0)
    assert IR.later_route_seconds("iA", probe_s=200.0, p_s=600.0) == pytest.approx(IR.A_OF_P * 600.0)
    assert IR.later_route_seconds("iB", probe_s=None, p_s=None) == 0.0


def test_the_plan_is_held_to_what_the_time_left_builds():
    from meshpipeline.engines.bodyfit.runner import ROUTES_SHARE
    assert IP.cells_for_time(None) is None and IP.cells_for_time(0) is None
    n = IP.cells_for_time(2700.0, 16)
    assert n == int(ROUTES_SHARE * 2700.0 * IP.FIRST_MESH_CELLS_PER_S)
    assert IP.cells_for_time(2700.0, 64) == pytest.approx(2 * n, rel=1e-6)   # four times the CPUs, twice the rate
    # six hours (the product's own clock) never holds a plan under the 20 M built without asking
    assert IP.cells_for_time(21600.0, 16) > 20_000_000


# ---------------------------------------------------------------- INT-tmp26: the ceiling and the estimate

def test_the_estimate_counts_one_tetrahedron_per_wall_triangle_once():
    a = np.full(100, 1e-4)
    h = np.full(100, 1e-3)
    tris = IP.TRI_MADE_PER_LAW * IP.wall_triangles(a, h)
    tets = IP.estimate_sized(1e-4, a, h, 0)
    assert IP.estimate_sized(1e-4, a, h, 10) == pytest.approx(tets + 10 * tris, rel=1e-6)


def test_under_the_limit_the_plan_keeps_the_cells_across_it_was_asked_for():
    # the internal plan passes one line as both its budget and its limit: under it nothing is squeezed
    P, F, R = _field()
    kw = {"points": P, "faces": F, "radius": R, "port_diameters": [0.05, 0.05], "volume_m3": 3e-5,
          "wall_area_m2": 6e-3, "layers": 10}
    free = IP.make_sizes(cell_limit=10 ** 12, soft_budget=10 ** 12, **kw)
    assert free["cells_across"] == pytest.approx(IP.CELLS_ACROSS) and free["needed_cells"] == free["estimated_cells"]
    line = int(1.01 * free["estimated_cells"])
    same = IP.make_sizes(cell_limit=line, soft_budget=line, **kw)
    assert same["cells_across"] == pytest.approx(IP.CELLS_ACROSS) and not same["notes"]
    held = IP.make_sizes(cell_limit=int(0.5 * free["estimated_cells"]),
                         soft_budget=int(0.5 * free["estimated_cells"]), **kw)
    assert held["estimated_cells"] < free["estimated_cells"] and held["notes"]
    assert held["needed_cells"] == free["estimated_cells"]


def test_the_internal_aim_is_the_external_one():
    from meshpipeline.engines import cell_need as CN
    from meshpipeline.engines.bodyfit import plan as P
    assert P.cell_aim() <= CN.build_without_asking()
    assert CN.build_without_asking() == 20_000_000
