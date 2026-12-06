"""WALL-join2: a wrapped wall still crossing itself at a few spots after every rung is cut open and closed again there,
never refused for them; a crossing spread over the wall is left to the refusal. WALL-join3: no step of the wall is
handed a clock under the progress watch."""
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.cad.alpha_wrap import gate as G
from meshpipeline.cad.alpha_wrap import reclose as RC
from meshpipeline.cad.alpha_wrap import stage as ST
from meshpipeline.cad.alpha_wrap.mesh_ops import weld


def _box(n: int = 30, L: float = 30.0):
    """A closed box surface, each face an n x n grid of quads split in two, facing out."""
    h = L / n
    faces = [  # origin, u, v with u x v outward
        ((0, 0, 0), (0, 1, 0), (1, 0, 0)), ((0, 0, L), (1, 0, 0), (0, 1, 0)),
        ((0, 0, 0), (1, 0, 0), (0, 0, 1)), ((0, L, 0), (0, 0, 1), (1, 0, 0)),
        ((0, 0, 0), (0, 0, 1), (0, 1, 0)), ((L, 0, 0), (0, 1, 0), (0, 0, 1))]
    tris = []
    for o, u, v in faces:
        o, u, v = np.array(o, float), np.array(u, float) * h, np.array(v, float) * h
        for i in range(n):
            for j in range(n):
                a, b, c, d = o + i * u + j * v, o + (i + 1) * u + j * v, o + (i + 1) * u + (j + 1) * v, o + i * u + (j + 1) * v
                tris += [(a, b, c), (a, c, d)]
    return weld(np.array(tris), tol=1e-9)


def _poked(points: int = 1):
    """The box with `points` points of its top pushed down through its bottom: the wall crosses itself there."""
    V, F = _box()
    V = V.copy()
    top = np.where(np.isclose(V[:, 2], 30.0) & (np.abs(V[:, 0] - 15.0) < 14.0) & (np.abs(V[:, 1] - 15.0) < 14.0))[0]
    order = np.argsort(np.hypot(V[top, 0] - 15.0, V[top, 1] - 15.0), kind="stable")
    sel = top[order[:points]]
    V[sel] += np.array([0.37, 0.21, 0.0])          # off the bottom grid lines (no edge-on-edge touch)
    V[sel, 2] = -1.0
    return V, F


def test_a_wall_crossing_itself_at_one_spot_is_closed_again_there():
    V, F = _poked(1)
    ck = G.checks(V, F, several=True)
    assert ck["crossing_triangles"] > 0 and ck["open_edges"] == 0 and not ck["passes"]
    V2, F2, rec, mended = RC.reclose(V, F)
    assert mended and rec["rule"] == RC.RULE and rec["patches"] >= 1
    ck2 = G.checks(V2, F2, several=True)
    # the delivered wall is sound: closed, one way out, crossing nowhere
    assert ck2["crossing_triangles"] == 0 and ck2["open_edges"] == 0 and ck2["shared_edges"] == 0
    assert ck2["passes"] or G.only_folds(ck2)
    assert ck2["volume_mm3"] == pytest.approx(30.0 ** 3, rel=0.02)
    # only the spot was touched: the rest of the wall is as it was
    assert rec["area_share"] <= RC.LOCAL_MAX_AREA_SHARE and rec["cut_triangles"] < 0.01 * len(F)
    assert "crossed itself at" in rec["words"] and "mm" in rec["words"]


def test_the_same_wall_is_closed_the_same_way_every_time():
    V, F = _poked(1)
    a = RC.reclose(V, F)
    b = RC.reclose(V, F)
    assert np.array_equal(a[0], b[0]) and np.array_equal(a[1], b[1]) and a[2]["places"] == b[2]["places"]


def test_a_crossing_spread_over_the_wall_is_left_to_the_refusal():
    V, F = _poked(150)
    V2, F2, rec, mended = RC.reclose(V, F)
    assert not mended and rec.get("widespread") is True
    assert V2 is not None and np.array_equal(F2, np.asarray(F))


def test_a_sound_wall_is_not_touched():
    V, F = _box(8)
    _V2, _F2, rec, mended = RC.reclose(V, F)
    assert not mended and rec["crossing_triangles"] == 0


def test_the_words_go_with_the_delivered_wall():
    from meshpipeline.cad.alpha_wrap.words import delivered_words
    rc = {"mended": True, "words": RC.words(1, [[1.0, 2.0, 3.0]])}
    said = delivered_words({"reason": "not_closed", "reclose": rc})
    assert "crossed itself at 1 spot (near (1, 2, 3) mm)" in said
    assert "crossed itself" not in delivered_words({"reason": "not_closed", "reclose": {**rc, "mended": False}})


def test_no_step_of_the_wall_gets_a_clock_under_the_watch(monkeypatch):
    from meshpipeline.cad.alpha_wrap import wrap as WR
    monkeypatch.setattr(WR, "WATCHED", [True])
    monkeypatch.setitem(ST._CLOCK, "stop", 0.0)               # even with no time "left"
    assert ST._cap(60.0) == float("inf") and ST._gate_s() == float("inf")
    monkeypatch.setattr(ST, "STEP_CLOCKS", [True])            # the old planned shares, behind the switch
    assert ST._cap(60.0) == ST.GATE_MIN_S
