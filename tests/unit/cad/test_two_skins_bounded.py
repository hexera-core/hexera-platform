"""SURF-21: a mid-face step that never returns is stopped, and the run goes on."""
from __future__ import annotations

import time

import pytest

pytest.importorskip("OCP")

from meshpipeline.cad import two_skins as TS  # noqa: E402


def _square(x0: float):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.gp import gp_Pln

    return BRepBuilderAPI_MakeFace(gp_Pln(), x0, x0 + 1.0, 0.0, 1.0).Face()


def test_faces_come_back_from_the_child_in_order():
    faces, extra = TS._bounded(lambda: ([_square(0.0), _square(5.0)], 1.5), 30.0)
    from OCP.BRepTools import BRepTools

    assert extra == 1.5 and len(faces) == 2
    assert BRepTools.UVBounds_s(faces[1])[0] == pytest.approx(5.0)


def test_a_step_that_never_returns_is_stopped():
    t0 = time.time()
    with pytest.raises(TimeoutError):
        TS._bounded(lambda: (time.sleep(60), None), 1.0)
    assert time.time() - t0 < 20.0


def test_a_trim_that_never_returns_keeps_the_mid_faces_as_made(monkeypatch):
    made = [_square(0.0)]
    monkeypatch.setattr(TS, "_worst_past", lambda faces, fa, fb, t_u: 0.5 * t_u)
    monkeypatch.setattr(TS, "_slabs", lambda skin, reach: time.sleep(60))
    monkeypatch.setattr(TS, "TRIM_DEADLINE_S", 1.0)
    got, cut, past = TS._over_both(made, made[0], made[0], 1.0)
    assert got is made and not cut and past == pytest.approx(0.5)
