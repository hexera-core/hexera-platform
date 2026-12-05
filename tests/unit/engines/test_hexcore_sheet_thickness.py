# Responsibility: WALL-tmp32 - a surface drawn with no thickness is wrapped two-sided at a thickness tied to the plan's
# wall cell, centred on it; faces drawn with real thickness are laid back onto the file; said once with the number.
"""WALL-tmp32: the thickness given to sheets drawn with no thickness."""
from __future__ import annotations

import numpy as np
import pytest


def _box(n: int = 3, size: float = 10.0, at: float = 0.0):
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
                        q.append(p + at)
                    T += [[q[0], q[1], q[2]], [q[0], q[2], q[3]]]
    return O.weld(np.asarray(T, float), tol=1e-9)


def test_closed_pieces_are_told_from_sheets():
    from meshpipeline.cad.alpha_wrap import wrap as WR
    V1, F1 = _box()
    # an open square sheet beside the box (two triangles), not touching it
    V2 = np.array([[20.0, 0, 0], [30.0, 0, 0], [30.0, 10.0, 0], [20.0, 10.0, 0]])
    F2 = np.array([[0, 1, 2], [0, 2, 3]]) + len(V1)
    F = np.vstack([F1, F2])
    got = WR.closed_piece_faces(F)
    assert got[: len(F1)].all() and not got[len(F1):].any()
    # a box with one face taken off is no longer closed
    assert not WR.closed_piece_faces(F1[2:]).any()


def test_a_file_of_sheets_is_wrapped_at_the_sheet_offset_and_said_with_the_number(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import mesh_ops as MO
    from meshpipeline.cad.alpha_wrap import wrap as WR
    calls: list = []

    def fake(soup, out, alpha, offset, *, timeout, exe=None, **_k):
        calls.append((alpha, offset))
        return {"ok": True, "faces": 100, "seconds": 1.0}
    monkeypatch.setattr(WR, "run_alphawrap", fake)
    V, F = _box(n=4, size=100.0)
    monkeypatch.setattr(MO, "read_wall", lambda p: (V, F))
    monkeypatch.setattr(WR, "hollow_share", lambda V_, F_, off: {"hollow": True, "share_under_limit": 0.9})
    w = WR.wrap_outside(tmp_path / "s.stl", tmp_path, 1000.0, timeout=1.0, sheets=True, sheet_offset=4.1)
    assert calls[0][1] == pytest.approx(4.1)
    assert w.record["sheets"]["thickness_mm"] == pytest.approx(8.2)
    assert w.record["sheets"]["thickness_rule"] == "WALL-tmp32"
    said = WR.sheet_thickness_words(8.2)
    assert said == ("The surfaces drawn with no thickness were given 8.2 mm so the flow can pass on both sides; a "
                    "finer wall size gives a thinner sheet.")
    # a file that is no sheets keeps the wrap's own offset
    calls.clear()
    monkeypatch.setattr(WR, "hollow_share", lambda V_, F_, off: {"hollow": False, "share_under_limit": 0.0})
    WR.wrap_outside(tmp_path / "s.stl", tmp_path, 1000.0, timeout=1.0, sheets=False, sheet_offset=4.1)
    assert calls[0][1] == pytest.approx(WR.sizes(1000.0)[1])
