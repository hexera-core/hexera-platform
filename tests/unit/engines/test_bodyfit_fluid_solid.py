"""INS-50 / INS-51: the fluid of an internal flow built as one closed CAD solid (engines/bodyfit/fluid_solid.py),
on small synthetic parts: a straight pipe, a tee, a bend, a mouth that is not flat, a side hole that must be
sealed, a closed valve (two fluids) and a part with one opening."""
from __future__ import annotations

import math

import numpy as np
import pytest

pytest.importorskip("OCP")

from meshpipeline.engines.bodyfit import fluid_solid as FS  # noqa: E402

R_IN, R_OUT, L = 0.010, 0.012, 0.100


def _cyl(r, h, p=(0, 0, 0), d=(0, 0, 1)):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*p), gp_Dir(*d)), r, h).Shape()


def _cut(a, b):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    return BRepAlgoAPI_Cut(a, b).Shape()


def _fuse(a, b):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    return BRepAlgoAPI_Fuse(a, b).Shape()


def _write(shape, tmp_path, name="part.brep"):
    from OCP.BRepTools import BRepTools
    p = tmp_path / name
    BRepTools.Write_s(shape, str(p))
    return p


def _circle(c, n, r, k=48):
    c, n = np.asarray(c, float), np.asarray(n, float)
    n = n / np.linalg.norm(n)
    a = np.cross(n, [1, 0, 0] if abs(n[0]) < 0.9 else [0, 1, 0])
    a /= np.linalg.norm(a)
    b = np.cross(n, a)
    t = np.linspace(0, 2 * math.pi, k, endpoint=False)
    return (c + r * (np.cos(t)[:, None] * a + np.sin(t)[:, None] * b)).tolist()


def _port(name, role, c, n, r=R_IN):
    return {"name": name, "role": role, "centroid": list(c), "normal": list(n), "area": math.pi * r * r,
            "rim": _circle(c, n, r)}


def _job(cad, ports, *, volume=None, interior=None, **kw):
    return {"cad": str(cad), "scale": 1.0, "ports": ports, "staged_volume_m3": volume,
            "interior_point": interior, "parallel": False, **kw}


def _tube(length=L, p=(0, 0, 0), d=(0, 0, 1)):
    return _cut(_cyl(R_OUT, length, p, d), _cyl(R_IN, length, p, d))


def test_straight_pipe_is_one_fluid_with_both_caps_on_the_part_loops(tmp_path):
    cad = _write(_tube(), tmp_path)
    ports = [_port("inlet", "inlet", (0, 0, 0), (0, 0, -1)), _port("outlet", "outlet", (0, 0, L), (0, 0, 1))]
    rec = FS.build(_job(cad, ports, volume=math.pi * R_IN ** 2 * L, interior=(0, 0, L / 2)), tmp_path)
    assert rec["ok"], rec
    assert rec["fluid_volumes"] == 1
    assert rec["caps_loop"] == 2 and rec["caps_disc"] == 0
    assert {c["name"] for c in rec["caps"]} == {"inlet", "outlet"}
    assert all(c["faces"] >= 1 for c in rec["caps"])
    assert rec["volume_m3"] == pytest.approx(math.pi * R_IN ** 2 * L, rel=1e-3)
    assert (tmp_path / FS.BREP_FILE).exists()


def test_tee_has_three_openings_on_one_fluid(tmp_path):
    outer = _fuse(_cyl(R_OUT, L, (-L / 2, 0, 0), (1, 0, 0)), _cyl(R_OUT, L / 2, (0, 0, 0), (0, 1, 0)))
    inner = _fuse(_cyl(R_IN, L, (-L / 2, 0, 0), (1, 0, 0)), _cyl(R_IN, L / 2, (0, 0, 0), (0, 1, 0)))
    cad = _write(_cut(outer, inner), tmp_path)
    ports = [_port("inlet", "inlet", (-L / 2, 0, 0), (-1, 0, 0)),
             _port("out_a", "outlet", (L / 2, 0, 0), (1, 0, 0)),
             _port("out_b", "outlet", (0, L / 2, 0), (0, 1, 0))]
    rec = FS.build(_job(cad, ports, interior=(0, 0, 0)), tmp_path)
    assert rec["ok"], rec
    # the junction may come out as two volumes sharing a face: still one fluid (a face two fluid volumes share
    # is never material)
    assert rec["fluid_volumes"] >= 1
    assert {c["name"] for c in rec["caps"]} == {"inlet", "out_a", "out_b"}
    assert rec["volume_m3"] > math.pi * R_IN ** 2 * L


def test_bend_meshes_between_its_two_ends(tmp_path):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeTorus
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    Rb = 0.05
    ax = gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1))
    part = _cut(BRepPrimAPI_MakeTorus(ax, Rb, R_OUT, math.pi / 2).Shape(),
                BRepPrimAPI_MakeTorus(ax, Rb, R_IN, math.pi / 2).Shape())
    cad = _write(part, tmp_path)
    ports = [_port("inlet", "inlet", (Rb, 0, 0), (0, -1, 0)), _port("outlet", "outlet", (0, Rb, 0), (-1, 0, 0))]
    want = math.pi * R_IN ** 2 * (math.pi / 2 * Rb)
    rec = FS.build(_job(cad, ports, volume=want), tmp_path)
    assert rec["ok"], rec
    assert rec["volume_m3"] == pytest.approx(want, rel=1e-2)


def test_a_mouth_that_is_not_flat_is_still_capped(tmp_path):
    # the outlet end cut by a cross cylinder: a saddle-shaped rim, no plane spans it
    Rc = 0.03
    tube = _tube(L + 0.02)
    cutter = _cyl(Rc, 0.2, (-0.1, 0, L + Rc), (1, 0, 0))
    part = _cut(tube, cutter)
    cad = _write(part, tmp_path)
    t = np.linspace(0, 2 * math.pi, 64, endpoint=False)
    x, y = R_IN * np.cos(t), R_IN * np.sin(t)
    z = L + Rc - np.sqrt(Rc ** 2 - y ** 2)
    rim = np.c_[x, y, z].tolist()
    out = {"name": "outlet", "role": "outlet", "centroid": [0, 0, float(z.mean())], "normal": [0, 0, 1],
           "area": math.pi * R_IN ** 2, "rim": rim}
    rec = FS.build(_job(cad, [_port("inlet", "inlet", (0, 0, 0), (0, 0, -1)), out]), tmp_path)
    assert rec["ok"], rec
    assert rec["caps_filling"] + rec["caps_disc"] >= 1


def test_a_side_hole_is_sealed_as_wall(tmp_path):
    part = _cut(_tube(), _cyl(0.002, 0.05, (0, 0, L / 2), (1, 0, 0)))
    cad = _write(part, tmp_path)
    ports = [_port("inlet", "inlet", (0, 0, 0), (0, 0, -1)), _port("outlet", "outlet", (0, 0, L), (0, 0, 1))]
    rec = FS.build(_job(cad, ports, interior=(0, 0, L / 2)), tmp_path)
    assert rec["ok"], rec
    assert rec["holes_sealed"] >= 1
    assert rec["volume_m3"] == pytest.approx(math.pi * R_IN ** 2 * L, rel=2e-2)


def test_a_closed_valve_gives_two_fluids_and_steps_aside(tmp_path):
    wall = 0.005
    inner = _fuse(_cyl(R_IN, L / 2 - wall / 2), _cyl(R_IN, L / 2 - wall / 2, (0, 0, L / 2 + wall / 2)))
    cad = _write(_cut(_cyl(R_OUT, L), inner), tmp_path)
    ports = [_port("inlet", "inlet", (0, 0, 0), (0, 0, -1)), _port("outlet", "outlet", (0, 0, L), (0, 0, 1))]
    rec = FS.build(_job(cad, ports), tmp_path)
    assert not rec["ok"]
    assert rec["code"] == "two_fluids"
    assert "inlet" in rec["words"] and "outlet" in rec["words"] and "standard mesher" in rec["words"]


def test_one_opening_steps_aside_before_any_boolean(tmp_path):
    cad = _write(_tube(), tmp_path)
    rec = FS.build(_job(cad, [_port("inlet", "inlet", (0, 0, 0), (0, 0, -1))]), tmp_path)
    assert not rec["ok"] and rec["code"] == "too_few_ports"


def test_too_many_faces_steps_aside_on_planned_work(tmp_path):
    cad = _write(_tube(), tmp_path)
    ports = [_port("inlet", "inlet", (0, 0, 0), (0, 0, -1)), _port("outlet", "outlet", (0, 0, L), (0, 0, 1))]
    rec = FS.build(_job(cad, ports, max_faces=2), tmp_path)
    assert not rec["ok"] and rec["code"] == "too_big"


def test_rim_of_a_lid_is_its_open_edges():
    tris = np.array([[[0, 0, 0], [1, 0, 0], [0, 1, 0]], [[1, 0, 0], [1, 1, 0], [0, 1, 0]]], float)
    rim = FS.rim_of(tris)
    assert len(rim) == 4 * 5
    assert FS.extent(rim) == pytest.approx(math.sqrt(2.0))


def test_components_and_volume_band():
    assert FS.components(3, [(0, 1)]) == [[0, 1], [2]]
    assert FS.volume_agrees(1.0, 1.5) and not FS.volume_agrees(1.0, 3.0) and FS.volume_agrees(1.0, None)
