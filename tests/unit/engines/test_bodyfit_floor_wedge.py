"""FLOOR-1: a wrapped wall leaving the floor at a grazing angle is laid in the floor there, the contact widened."""
from __future__ import annotations

import numpy as np

from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
from meshpipeline.engines.bodyfit import wall_spot_mend as WM
from meshpipeline.engines.bodyfit import wrap_floor


def _dome(ws, centre_z=9.9, radius=10.0, rings=40, seg=48):
    """A sphere cut by the floor z = 0 just above its bottom (a tyre on the ground): open along the contact, facing out."""
    z0 = -centre_z
    lat0 = np.arcsin(np.clip(z0 / radius, -1, 1))
    lats = np.linspace(lat0, np.pi / 2, rings + 1)[:-1]
    pts, rows = [], []
    for lat in lats:
        for k in range(seg):
            t = 2 * np.pi * k / seg
            pts.append([radius * np.cos(lat) * np.cos(t), radius * np.cos(lat) * np.sin(t), centre_z + radius * np.sin(lat)])
    pts.append([0.0, 0.0, centre_z + radius])
    P = np.asarray(pts)
    P[:seg, 2] = 0.0
    top = len(P) - 1
    for i in range(rings - 1):
        for k in range(seg):
            a, b = i * seg + k, i * seg + (k + 1) % seg
            c, d = a + seg, b + seg
            rows += [[a, b, d], [a, d, c]]
    last = (rings - 1) * seg
    rows += [[last + k, last + (k + 1) % seg, top] for k in range(seg)]
    T = np.asarray(rows)
    BM._write_stl(ws / BM.SURFACE_STL, P[T])
    return P, T


def test_grazing_contact_is_widened(tmp_path, monkeypatch):
    P, T = _dome(tmp_path)
    monkeypatch.setattr(wrap_floor, "box_round_wall", lambda ws, spec, rec: 0)
    spec = {"ground": {"axis": 2, "at_m": 0.0, "side": "min"}, "wrapped": True}
    got = WM.floor_wedge(tmp_path, spec, P[:48].tolist())     # checkMesh named the whole contact
    assert got.get("changed"), got
    assert got["laid"] > 0 and got["moved_max_mm"] > 0
    V, T2 = BM._read_wall(tmp_path)
    # every triangle next to the contact now leaves the floor at the rule's angle or more
    on = np.abs(V[:, 2]) < 1e-6
    E = np.vstack([T2[:, [0, 1]], T2[:, [1, 2]], T2[:, [2, 0]]])
    sel = on[E[:, 0]] & ~on[E[:, 1]]
    d = V[E[sel, 1]] - V[E[sel, 0]]
    ang = np.degrees(np.arctan2(d[:, 2], np.linalg.norm(d[:, :2], axis=1)))
    assert len(ang) and ang.min() >= WM.FLOOR_WEDGE_DEG - 0.5, ang.min()


def test_steep_contact_is_left(tmp_path, monkeypatch):
    _P, _T = _dome(tmp_path, centre_z=2.0)          # cut well up the sphere: the wall leaves the floor steeply
    monkeypatch.setattr(wrap_floor, "box_round_wall", lambda ws, spec, rec: 0)
    before = (tmp_path / BM.SURFACE_STL).read_bytes()
    spec = {"ground": {"axis": 2, "at_m": 0.0, "side": "min"}, "wrapped": True}
    got = WM.floor_wedge(tmp_path, spec, [[np.sqrt(100 - 4.0), 0.0, 0.0]])
    assert not got.get("changed")
    assert (tmp_path / BM.SURFACE_STL).read_bytes() == before


def test_not_wrapped_or_no_ground_does_nothing(tmp_path):
    _dome(tmp_path)
    assert WM.floor_wedge(tmp_path, {"wrapped": True}, [[1.0, 0.0, 0.0]]) == {}
    assert WM.floor_wedge(tmp_path, {"ground": {"axis": 2, "at_m": 0.0, "side": "min"}}, [[1.0, 0.0, 0.0]]) == {}
