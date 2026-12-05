"""WALL-tmp34: the wall gets the triangles its size field asks for; only counts cap it."""
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.cad.alpha_wrap import remesh as RM
from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
from meshpipeline.engines.bodyfit import wrapped_run as WRP

TOOL_NAMES = ("mmg", "cgal", "gmsh", "snappy", "openfoam", "octree", "alpha", "remesh", "wall-tmp", "wrap-",
              "traceback", "error", "exception", "p_band")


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


@pytest.fixture(autouse=True)
def _switch_off():
    was = BM.TIME_FIT[0]
    BM.TIME_FIT[0] = False
    yield
    BM.TIME_FIT[0] = was


# ------------------------------------------------------------------------------------------- the cap from counts ----
def test_the_cap_is_the_ceiling_over_the_cells_each_wall_triangle_brings():
    big_room = 1e15                                           # memory never binds here
    cap = BM.wall_count_cap({"layers": 5, "budget": 20_000_000}, room=big_room)
    assert cap["rule"] == "WALL-tmp34" and cap["by"] == "cells" and cap["cubes"] == 0.0
    assert cap["cells_per_triangle"] == 5 + BM.P_BAND_PER_TRIANGLE == 8.0
    assert cap["allowed"] == 2_500_000                       # 20 M / (5 layers + 3 band)
    # a ceiling change changes the cap; a count the user typed wins both ways
    assert BM.wall_count_cap({"layers": 5, "budget": 40_000_000}, room=big_room)["allowed"] == 5_000_000
    assert BM.wall_count_cap({"layers": 5, "budget": 4_000_000}, room=big_room)["allowed"] == 500_000
    assert BM.wall_count_cap({"layers": 0, "budget": 20_000_000}, room=big_room)["allowed"] == 6_666_666
    # no budget in the spec: the plan's own ceiling function
    from meshpipeline.engines.bodyfit import plan as P
    assert BM.wall_count_cap({"layers": 5}, room=big_room)["ceiling"] == P.cell_ceiling({"layers": 5})


def test_the_memory_bound_is_the_plan_machines_and_binds_when_smaller():
    spec = {"layers": 5, "budget": 20_000_000, "hexcore": True, "estimated_cells": 8_000_000}
    cap = BM.wall_count_cap(spec, room=19e9)
    n = int((19e9 - BM.P_MEM_FLOOR) / (BM.P_MEM_PER_CELL * 8.0))
    assert cap["memory"] == n
    assert cap["allowed"] == min(n, 2_500_000) and cap["by"] == ("memory" if n < 2_500_000 else "cells")
    # the room from the plan (never the box): the same spec, the same cap
    assert BM.wall_count_cap(spec) == BM.wall_count_cap(dict(spec))


def test_the_count_path_reads_no_time(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("the time fit was read on the count path")
    monkeypatch.setattr(WRP, "fit_triangles", boom)
    monkeypatch.setattr(WRP, "early_check", boom)
    info = {"attempt_min": 18.0, "cap_min": 60.0}
    assert BM._early_check(info) is None
    spec = {"layers": 5, "estimated_cells": 2_000_000}
    assert BM._fit_triangles(info, spec, room=19e9) == BM._memory_fit(spec, room=19e9)
    assert BM._fit_triangles(info) is None
    # attempt minutes play no part in the cap
    a = BM.wall_count_cap({"layers": 5, "budget": 20_000_000}, room=1e15)
    b = BM.wall_count_cap({"layers": 5, "budget": 20_000_000, "wrap": {"attempt_min": 3.0}}, room=1e15)
    assert a == b


def test_the_switch_on_restores_the_old_aim_exactly():
    BM.TIME_FIT[0] = True
    assert BM._fit_triangles({"attempt_min": 60.0}) == WRP.fit_triangles(60.0)
    spec12 = {"layers": 5, "estimated_cells": 12_000_000}
    assert BM._fit_triangles({"attempt_min": 60.0}, spec12, room=19e9) == 666_666
    assert BM._fit_triangles({"attempt_min": 60.0, "budget_lifted": True}) is None
    assert BM._early_check({"attempt_min": 60.0, "cap_min": 60.0}) is not None


# ------------------------------------------------------------------------------------- coarsening when it binds ----
def test_a_binding_cap_coarsens_only_the_sizes_under_the_main_cell_first():
    V, F = _box(n=10)
    est = RM.estimator(V, F)
    hm = 2.0
    sv = np.full(len(V), hm)
    fine = V[:, 0] < 1e-9                                     # one face refined
    sv[fine] = 0.25
    asked, panels = est(sv), est(np.full(len(V), hm))
    allowed = 0.5 * (asked + panels)
    sv2, hm2, s, g = RM.count_coarsen(sv, hm, est, allowed)
    assert hm2 == hm and g == 1.0 and s >= np.sqrt(asked / allowed)
    assert np.all(sv2[~fine] == hm)                           # the main cell kept
    assert np.all(sv2[fine] > 0.25) and np.all(sv2 <= hm)
    assert est(sv2) <= allowed * (1 + 1e-9)
    # only when even a wall all at the main cell is over the cap, the main cell is scaled too
    sv3, hm3, s3, g3 = RM.count_coarsen(sv, hm, est, 0.5 * panels)
    assert s3 == pytest.approx(np.sqrt(asked / (0.5 * panels))) and g3 > 1.0 and hm3 == pytest.approx(hm * g3)
    assert est(sv3) == pytest.approx(0.5 * panels, rel=1e-9)
    # under the cap: untouched
    sv4, hm4, s4, g4 = RM.count_coarsen(sv, hm, est, 2 * asked)
    assert (s4, g4, hm4) == (1.0, 1.0, hm) and np.array_equal(sv4, sv)


def _fake(monkeypatch, made: list, out=lambda k: _box(n=6)):
    def fake_mmgs(exe, workdir, V_, F_, ref, sv, bounds, *, hmin, hmax, timeout):
        made.append((hmax, np.asarray(sv, float).copy()))
        return out(len(made))
    monkeypatch.setattr(RM, "_mmgs", fake_mmgs)
    monkeypatch.setattr(RM, "smooth_crossings", lambda W, G: (W, {"rounds": [0]}))


def test_the_remesh_on_the_count_path_records_count_cap_and_keeps_the_main_cell(tmp_path, monkeypatch):
    V, F = _box(n=8)
    hm = 2.0
    sizes = np.full(len(V), hm)
    sizes[V[:, 2] < 1e-9] = 0.3                               # the plan's own refinement on one face
    est = RM.estimator(V, F)
    asked, panels = est(sizes), est(np.full(len(V), hm))
    allowed = int(0.5 * (asked + panels))
    made: list = []
    _fake(monkeypatch, made)                                  # 432 triangles made: under the cap, one pass
    cap = {"allowed": allowed, "by": "cells", "ceiling": 20_000_000, "cubes": 0.0, "cells_per_triangle": 8.0}
    _W, G, rec = RM.remesh(V, F, tmp_path, hmax=hm, hmin=0.01, thin_floor=0.01, timeout=60, exe="mmgs",
                           sizes=sizes, cap=cap, budget=RM.FIELD_UNCAPPED)
    assert len(made) == 1 and made[0][0] == hm               # the main cell handed on as planned
    cc = rec["count_cap"]
    assert (cc["rule"], cc["asked"], cc["allowed"], cc["bound"]) == ("WALL-tmp34", int(round(asked)), allowed, True)
    assert cc["scale"] > 1.0 and cc["main_cell_scale"] == 1.0 and cc["triangles"] == len(G)
    sent = made[0][1]
    assert np.all(sent[sizes >= hm] == hm) and np.all(sent[sizes < hm] > 0.3)
    assert "budget_limited" not in rec and "first_pass_aimed" not in rec
    # the cells the full detail needs, said in plain words
    assert cc["asked_cells"] == int(round(asked * 8.0))
    from meshpipeline.cad.alpha_wrap.words import delivered_words
    said = delivered_words({"remesh": rec, "reason": "not_closed"})
    assert f"The wall follows the edges with {len(G):,} triangles; fully following them would need about" in said
    assert "ask for it if wanted" in said


def test_a_cap_that_does_not_bind_leaves_the_field_as_asked(tmp_path, monkeypatch):
    V, F = _box(n=8)
    made: list = []
    _fake(monkeypatch, made)
    sizes = np.full(len(V), 2.0)
    sizes[V[:, 2] < 1e-9] = 0.3
    _W, _G, rec = RM.remesh(V, F, tmp_path, hmax=2.0, hmin=0.01, thin_floor=0.01, timeout=60, exe="mmgs",
                            sizes=sizes, cap={"allowed": 10_000_000, "cells_per_triangle": 8.0})
    assert len(made) == 1 and np.array_equal(made[0][1], np.clip(sizes, 0.01, 2.0))
    assert rec["count_cap"]["bound"] is False and "words" not in rec["count_cap"]
    from meshpipeline.cad.alpha_wrap.words import delivered_words
    assert "fully following" not in delivered_words({"remesh": rec, "reason": "not_closed"})


def test_a_first_pass_over_the_cap_is_made_once_more_under_it_with_no_time_check(tmp_path, monkeypatch):
    V, F = _box(n=8)
    made: list = []
    _fake(monkeypatch, made, out=lambda k: _box(n=20) if k == 1 else _box(n=10))   # 4,800 then 1,200
    sizes = np.full(len(V), 2.0)
    _W, G, rec = RM.remesh(V, F, tmp_path, hmax=2.0, hmin=0.01, thin_floor=0.01, timeout=60, exe="mmgs",
                           sizes=sizes, cap={"allowed": 2_000, "cells_per_triangle": 8.0},
                           early=lambda n, f: "never asked on the count path")
    assert len(made) == 2 and len(G) == 1200
    two = rec["count_cap"]["second_pass"]
    assert two["first_triangles"] == 4800 and two["triangles"] == 1200 and "failed" not in two


def test_a_fake_slow_clock_changes_nothing(tmp_path, monkeypatch):
    V, F = _box(n=8)
    sizes = np.full(len(V), 2.0)
    sizes[V[:, 2] < 1e-9] = 0.3
    cap = {"allowed": 400, "cells_per_triangle": 8.0, "ceiling": 3200}

    def run(where):
        made: list = []
        _fake(monkeypatch, made, out=lambda k: _box(n=20) if k == 1 else _box(n=6))
        _W, G, rec = RM.remesh(V, F, where, hmax=2.0, hmin=0.01, thin_floor=0.01, timeout=60, exe="mmgs",
                               sizes=sizes, cap=cap)
        return made, len(G), dict(rec["count_cap"])
    a = run(tmp_path / "a")
    t = [0.0]

    def slow() -> float:
        t[0] += 10_000.0                                       # every read of the clock: hours later
        return t[0]
    monkeypatch.setattr(RM.time, "monotonic", slow)
    b = run(tmp_path / "b")
    assert len(a[0]) == len(b[0]) == 2 and a[1] == b[1]
    for (h1, s1), (h2, s2) in zip(a[0], b[0], strict=True):
        assert h1 == h2 and np.array_equal(s1, s2)
    assert a[2] == b[2]


def test_the_refusal_size_rises_with_the_cap():
    assert RM.hard_cap(None) == RM.TRI_HARD_CAP
    assert RM.hard_cap(2_500_000) == RM.TRI_HARD_CAP
    assert RM.hard_cap(6_666_666) >= 6_666_666


def test_the_words_name_no_tool_and_say_the_cells_past_the_ceiling():
    from meshpipeline.cad.alpha_wrap.words import count_cap_words
    cc = {"bound": True, "triangles": 2_431_200, "asked": 4_100_000, "cells_per_triangle": 8.0, "cubes": 0.0,
          "ceiling": 20_000_000}
    said = count_cap_words(cc)
    assert said == ("The wall follows the edges with 2,431,200 triangles; fully following them would need about "
                    "33 million cells, more than the 20 million built without asking: ask for it if wanted.")
    low = said.lower()
    assert not any(w in low for w in TOOL_NAMES)
    assert count_cap_words({**cc, "bound": False}) == ""
