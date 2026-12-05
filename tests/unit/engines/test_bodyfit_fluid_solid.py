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


def test_a_fluid_the_staged_wall_disagrees_with_is_kept_aside_whole_for_the_wrap_to_weigh(tmp_path):
    # INT-tmp27: the staged wall's volume 40x the pipe's bore (it bounded something else): the solid is refused as
    # before, but written aside with every record field, so the inside wrap can arbitrate
    cad = _write(_tube(), tmp_path)
    ports = [_port("inlet", "inlet", (0, 0, 0), (0, 0, -1)), _port("outlet", "outlet", (0, 0, L), (0, 0, 1))]
    rec = FS.build(_job(cad, ports, volume=40 * math.pi * R_IN ** 2 * L, interior=(0, 0, L / 2)), tmp_path)
    assert not rec["ok"] and rec["code"] == "volume_off" and rec["held_brep"] == FS.HELD_BREP
    assert (tmp_path / FS.HELD_BREP).exists() and not (tmp_path / FS.BREP_FILE).exists()
    assert {c["name"] for c in rec["caps"]} == {"inlet", "outlet"} and rec["fluid_volumes"] == 1


def test_the_solids_own_boundary_is_written_by_patch_for_the_checks(tmp_path):
    # INT-tmp27: the run that meshes the kernel's solid is checked against the solid's own faces
    import json

    from meshpipeline.cad.stl_io import read_stl_solids
    from meshpipeline.engines.bodyfit.internal import FLUID_BOUNDARY, closed_volume, write_solid_boundary
    cad = _write(_tube(), tmp_path)
    ports = [_port("inlet", "inlet", (0, 0, 0), (0, 0, -1)), _port("outlet", "outlet", (0, 0, L), (0, 0, 1))]
    rec = FS.build(_job(cad, ports, volume=math.pi * R_IN ** 2 * L, interior=(0, 0, L / 2)), tmp_path)
    (tmp_path / FS.RECORD_FILE).write_text(json.dumps(rec, default=float))
    assert write_solid_boundary(tmp_path, "pipe_wall")
    solids = read_stl_solids(tmp_path / FLUID_BOUNDARY)
    assert set(solids) == {"pipe_wall", "inlet", "outlet"}
    tris = np.concatenate([np.asarray(v, float).reshape(-1, 3, 3) for v in solids.values()])
    assert abs(closed_volume(tris)) == pytest.approx(math.pi * R_IN ** 2 * L, rel=0.02)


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
    # INS-52: the saddle is capped by a filling surface on the part's own loop - it cuts nothing and closes the fluid
    assert rec["caps_filling"] == 1 and rec["caps_disc"] == 0, rec
    want = math.pi * R_IN ** 2 * L
    assert want < rec["volume_m3"] < want + math.pi * R_IN ** 2 * 0.003


def _slot_part():
    """A tube closed at the top, its outlet a slot through the curved side wall (rim on the outer cylinder)."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    b, a = 0.004, 0.010
    body = _cut(_cyl(R_OUT, L), _cyl(R_IN, L - 0.005))
    slot = BRepPrimAPI_MakeBox(gp_Pnt(-b, 0.0, L / 2 - a), gp_Pnt(b, 0.05, L / 2 + a)).Shape()
    part = _cut(body, slot)
    ys = math.sqrt(R_OUT ** 2 - b ** 2)
    x = np.linspace(-b, b, 17)
    z = np.linspace(L / 2 - a, L / 2 + a, 33)
    y_arc = np.sqrt(R_OUT ** 2 - x ** 2)
    rim = np.vstack([np.c_[x, y_arc, np.full_like(x, L / 2 - a)], np.c_[x, y_arc, np.full_like(x, L / 2 + a)],
                     np.c_[np.full_like(z, -b), np.full_like(z, ys), z], np.c_[np.full_like(z, b), np.full_like(z, ys), z]])
    out = {"name": "outlet", "role": "outlet", "centroid": [0.0, float(y_arc.mean()), L / 2], "normal": [0, 1, 0],
           "area": 4 * a * b, "rim": rim.tolist()}
    return part, out, (b, a)


def test_a_slot_through_a_curved_wall_is_capped_on_its_own_loop(tmp_path):
    part, out, (b, a) = _slot_part()
    cad = _write(part, tmp_path)
    rec = FS.build(_job(cad, [_port("inlet", "inlet", (0, 0, 0), (0, 0, -1)), out]), tmp_path)
    assert rec["ok"], rec
    assert rec["caps_filling"] == 1 and rec["caps_disc"] == 0, rec
    assert rec["holes_sealed"] == 0
    # the bore plus the slot through the wall, no more (the cap neither cuts the passage nor bulges out)
    bore = math.pi * R_IN ** 2 * (L - 0.005)
    assert bore < rec["volume_m3"] < bore + 4 * a * b * (R_OUT - R_IN) * 1.6


def test_a_cap_that_cuts_the_passage_is_refused():
    from OCP.BRepTools import BRepTools
    tube = _tube()
    edges_wire = FS._disc({"name": "x", "centroid": [0, 0, L / 2], "normal": [0, 0, 1], "area": 0.0,
                           "rim": _circle((0, 0, L / 2), (0, 0, 1), 1.2 * R_OUT)})
    wire = BRepTools.OuterWire_s(edges_wire)
    size = 2 * 1.5 * R_OUT
    fault = FS.cap_fault(edges_wire, wire, FS._boxed(FS._explore(tube, "face")), size)
    assert "cuts the passage" in fault
    # the same disc away from the tube meets nothing
    assert FS.cap_fault(edges_wire, wire, FS._boxed(FS._explore(_tube(p=(0.1, 0, 0)), "face")), size) == ""


def test_a_gap_in_the_wall_is_found_where_the_fill_escapes(tmp_path):
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound
    g = 0.004
    comp = TopoDS_Compound()
    bld = BRep_Builder()
    bld.MakeCompound(comp)
    bld.Add(comp, _tube(L / 2 - g / 2))
    bld.Add(comp, _tube(L / 2 - g / 2, (0, 0, L / 2 + g / 2)))
    cad = _write(comp, tmp_path)
    ports = [_port("inlet", "inlet", (0, 0, 0), (0, 0, -1)), _port("outlet", "outlet", (0, 0, L), (0, 0, 1))]
    rec = FS.build(_job(cad, ports, leak_cells=400_000), tmp_path)
    assert not rec["ok"] and rec["code"] == "leak", rec
    pb = rec["problem"]
    assert pb["kind"] == "leak" and pb["users_to_settle"] and pb["inlet"] == "inlet"
    assert abs(pb["at_mm"][2] - L / 2 * 1000) < 15.0, pb
    assert "inlet" in pb["words"] and "mm" in pb["words"]


def test_leak_offer_reads_against_the_users_leak_size():
    words, size = FS.leak_offer(0.8, 0.0)
    assert size == 1.0 and "1 mm" in words
    words, size = FS.leak_offer(0.8, 2.0)
    assert size is None and "your leak size" in words
    words, size = FS.leak_offer(None, 0.0)
    assert size is None and "missing" in words
    assert FS.nice_up(0.37) == 0.4 and FS.nice_up(1.2) == 1.5 and FS.nice_up(7.2) == 7.5 and FS.nice_up(7.0) == 7.0


def test_overlapping_bodies_are_found():
    a = _cyl(R_OUT, 0.06)
    b = _cyl(R_OUT, 0.06, (0, 0, 0.04))
    n, at = FS._overlap([a, b], 0.1)
    assert n == 2 and 0.04 < at[2] < 0.06
    assert FS._overlap([a, _cyl(R_OUT, 0.03, (0, 0, 0.07))], 0.1) is None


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
    # INS-53: the stage is told which inlet does not reach which outlet
    pb = rec["problem"]
    assert pb["kind"] == "not_connected" and pb["inlet"] == "inlet" and pb["not_reached"] == ["outlet"]
    assert pb["words"].startswith("Inlet does not reach outlet")
    # ...and where: the two spaces come nearest at the valve, the part 5 mm thick between them
    assert pb["wall_mm"] == pytest.approx(wall * 1000.0, rel=0.05)
    assert abs(pb["at_mm"][2] - L / 2 * 1000.0) < 1.0


def test_a_passage_cut_into_volumes_by_faces_across_it_is_still_one_fluid(tmp_path):
    # INS-53: two faces across the bore cut it into three volumes, the middle one with no opening of its own; the
    # fill read inlet and outlet as separate spaces (136497 on the CFD board, where today's mesher meshes one space)
    from OCP.BRep import BRep_Builder
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
    from OCP.TopoDS import TopoDS_Compound
    comp = TopoDS_Compound()
    b = BRep_Builder()
    b.MakeCompound(comp)
    b.Add(comp, _tube())
    for z in (L / 3, 2 * L / 3):
        b.Add(comp, BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(0, 0, z), gp_Dir(0, 0, 1)),
                                            -1.1 * R_IN, 1.1 * R_IN, -1.1 * R_IN, 1.1 * R_IN).Face())
    cad = _write(comp, tmp_path)
    ports = [_port("inlet", "inlet", (0, 0, 0), (0, 0, -1)), _port("outlet", "outlet", (0, 0, L), (0, 0, 1))]
    rec = FS.build(_job(cad, ports), tmp_path)
    assert rec["ok"], rec
    assert rec["bridging_volumes"] == 1
    assert rec["volume_m3"] == pytest.approx(math.pi * R_IN ** 2 * L, rel=2e-2)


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


def _slit_outlet(slit: float, w: float = 0.002):
    """The outlet of a tube whose end has a slit of depth `slit` cut down its side: the staged lid's rim runs round the
    mouth and down both sides of the slit (its centre a little below the mouth, as a lid over both lies)."""
    mouth = [p for p in _circle((0, 0, L), (0, 0, 1), R_IN, 96) if not (abs(p[0]) < w / 2 and p[1] > 0)]
    y = math.sqrt(R_IN ** 2 - (w / 2) ** 2)
    z = np.linspace(L - slit, L, 12)
    sides = [[s * w / 2, y, float(zz)] for s in (-1, 1) for zz in z]
    rim = mouth + sides + [[float(x), y, L - slit] for x in np.linspace(-w / 2, w / 2, 5)]
    cz = (math.pi * R_IN ** 2 * L + w * slit * (L - slit / 2)) / (math.pi * R_IN ** 2 + w * slit)
    return {"name": "outlet", "role": "outlet", "centroid": [0.0, 0.0, cz], "normal": [0, 0, 1],
            "area": math.pi * R_IN ** 2 + w * slit, "rim": rim}


def test_a_disc_deeper_than_a_tenth_of_the_opening_is_not_the_opening():
    # INT-tmp38: a flat mouth's disc sits DISC_INSET inside it; a rim that dips half the bore down a slit puts the
    # disc below all of it
    flat = _port("outlet", "outlet", (0, 0, L), (0, 0, 1))
    assert FS.disc_depth(flat) == pytest.approx(FS.DISC_INSET, rel=1e-6)
    assert FS.disc_depth(_slit_outlet(0.01 * R_IN)) <= FS.DISC_DEPTH_MAX
    assert FS.disc_depth(_slit_outlet(R_IN)) > FS.DISC_DEPTH_MAX


def test_a_deep_disc_stops_the_build_on_that_opening_and_a_shallow_one_still_builds(tmp_path, monkeypatch):
    # INT-tmp38: no loop found on either rim, so both caps are discs. A disc below a slit half a bore deep would end
    # the passage short of the mouth (a slit along a part's outlet: 29% of the fluid and 7 mm of its bore cut off) - the
    # build stops on that cap before any boolean, and the run meshes the staged wall with its own lid (INT-tmp15)
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    monkeypatch.setattr(FS, "_rim_loop", lambda edges, p, boxed: (None, "", "no closed loop along the rim"))
    inlet = _port("inlet", "inlet", (0, 0, 0), (0, 0, -1))
    slit = R_IN
    part = _cut(_tube(), BRepPrimAPI_MakeBox(gp_Pnt(-0.001, 0.0, L - slit), gp_Pnt(0.001, 2 * R_OUT, L + 0.01)).Shape())
    rec = FS.build(_job(_write(part, tmp_path), [inlet, _slit_outlet(slit)], interior=(0, 0, L / 2)), tmp_path)
    assert not rec["ok"] and rec["code"] == "port_off_fluid", rec
    assert set(rec["disc_too_deep"]) == {"outlet"} and rec["problem"]["rule"] == FS.RULE_DISC_DEPTH
    assert rec["problem"]["openings"] == ["outlet"] and "volumes" not in rec
    assert not (tmp_path / FS.BREP_FILE).exists()
    # the same tube with a flat mouth: its disc just inside builds as before
    flat = _port("outlet", "outlet", (0, 0, L), (0, 0, 1))
    rec = FS.build(_job(_write(_tube(), tmp_path, "flat.brep"), [inlet, flat], interior=(0, 0, L / 2)), tmp_path)
    assert rec["ok"], rec
    assert rec["caps_disc"] == 2 and "disc_too_deep" not in rec
    assert rec["volume_m3"] == pytest.approx(math.pi * R_IN ** 2 * L, rel=0.02)


def test_a_thin_walled_throat_is_capped_on_the_bores_loop_not_the_metals_outer_crease(tmp_path):
    # INS-52, 139975 on the board: a funnel ending in a tube 8 mm bore, 0.5 mm wall; the inlet declared at the throat
    # with the outer crease's 9 mm rim. That loop's cap cuts the metal; the next loop in the plane - the bore's - is
    # the fluid's mouth, so the cap sits at the throat (it was a disc 0.27 mm inside it)
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCone
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    r, t, h, H = 0.004, 0.0005, 0.012, 0.020
    ax = gp_Ax2(gp_Pnt(0, 0, -H), gp_Dir(0, 0, 1))
    funnel = _cut(BRepPrimAPI_MakeCone(ax, 0.020 + t, r + t, H).Shape(), BRepPrimAPI_MakeCone(ax, 0.020, r, H).Shape())
    tube = _cut(_cyl(r + t, h), _cyl(r, h))
    cad = _write(_fuse(funnel, tube), tmp_path)
    ports = [_port("inlet", "inlet", (0, 0, 0), (0, 0, -1), r=r + t), _port("outlet", "outlet", (0, 0, h), (0, 0, 1), r=r)]
    rec = FS.build(_job(cad, ports, interior=(0, 0, h / 2)), tmp_path)
    assert rec["ok"], rec
    assert rec["caps_disc"] == 0 and rec["caps_loop"] == 2, rec
    assert rec["volume_m3"] == pytest.approx(math.pi * r * r * h, rel=2e-3)
