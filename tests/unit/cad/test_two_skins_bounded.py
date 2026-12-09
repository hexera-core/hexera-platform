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


def _offset_of_c0_bspline():
    """A half-offset of a B-spline with a C0 knot, made as BRepOffset makes it (no C1 check): fine in memory, refused
    by the binary reader's checking constructor (IGES B-splines often carry such a knot)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.Geom import Geom_BSplineSurface, Geom_OffsetSurface
    from OCP.gp import gp_Pnt
    from OCP.TColgp import TColgp_Array2OfPnt
    from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal

    def arr(vals, cls=TColStd_Array1OfReal):
        a = cls(1, len(vals))
        for i, v in enumerate(vals, 1):
            a.SetValue(i, v)
        return a

    pp = TColgp_Array2OfPnt(1, 5, 1, 4)
    for i in range(1, 6):
        for j in range(1, 5):
            pp.SetValue(i, j, gp_Pnt(i * 10.0, j * 10.0, ((i % 3) - 1) * 2.0))
    c0 = Geom_BSplineSurface(pp, arr([0.0, 0.5, 1.0]), arr([0.0, 1.0]), arr([3, 2, 3], TColStd_Array1OfInteger),
                             arr([4, 4], TColStd_Array1OfInteger), 2, 3)
    return BRepBuilderAPI_MakeFace(Geom_OffsetSurface(c0, 2.1, True), 1e-7).Face()


def test_surf21b_a_face_the_binary_reader_refuses_still_comes_back_from_the_child():
    from OCP.BinTools import BinTools
    from OCP.BRep import BRep_Tool
    from OCP.TopoDS import TopoDS_Shape

    face = _offset_of_c0_bspline()
    with pytest.raises(Exception, match="ReadSurface"):        # the failure this is about, as the real part had it
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            BinTools.Write_s(face, os.path.join(tmp, "f.bin"))
            BinTools.Read_s(TopoDS_Shape(), os.path.join(tmp, "f.bin"))
    faces, extra = TS._bounded(lambda: ([_square(0.0), face], 2), 30.0)
    assert extra == 2 and len(faces) == 2
    assert BRep_Tool.Surface_s(faces[1]).DynamicType().Name() == "Geom_OffsetSurface"


def _spin(seconds: float = 600.0):
    """Busy for `seconds` of CPU (a model step that never returns spins: an OCC loop, not a sleep)."""
    t0 = time.process_time()
    while time.process_time() - t0 < seconds:
        pass


def test_a_step_that_never_returns_is_stopped():
    t0 = time.time()
    with pytest.raises(TimeoutError):
        TS._bounded(lambda: (_spin(), None), 1.0)
    assert time.time() - t0 < 20.0


def test_surf21b_a_step_that_does_no_work_is_stopped_after_the_stall_wait(monkeypatch):
    monkeypatch.setattr(TS, "STALL_WALL_S", 2.0)
    t0 = time.time()
    with pytest.raises(TimeoutError):
        TS._bounded(lambda: (time.sleep(600), None), 1.0)
    assert time.time() - t0 < 20.0


def test_surf21b_waiting_on_the_wall_clock_is_not_work():
    # (a loaded machine: the child waits 3 s for the CPU yet works well under its 1 s limit - not stopped)
    faces, extra = TS._bounded(lambda: (time.sleep(3.0), [_square(0.0)])[1:] + ("done",), 1.0)
    assert len(faces) == 1 and extra == "done"


def test_surf21b_a_unit_that_stalls_is_passed_over_and_the_work_before_it_kept():
    def step():
        made = []
        for k in range(4):
            if TS._unit(f"unit {k}"):
                continue
            if k == 2:
                _spin()
            made.append(_square(2.0 * k))
            TS._checkpoint(made, k)
        return made, "all"

    with pytest.raises(TS.Stalled) as info:
        TS._bounded(step, 1.0)
    assert info.value.unit == 2 and info.value.label == "unit 2"
    faces, extra = info.value.partial
    assert len(faces) == 2 and extra == 1                     # (units 0 and 1 kept)
    faces, extra = TS._bounded(step, 1.0, skip={2})
    assert len(faces) == 3 and extra == "all"                # (unit 2 passed over, unit 3 done)


def test_a_trim_that_never_returns_keeps_the_mid_faces_as_made(monkeypatch):
    made = [_square(0.0)]
    monkeypatch.setattr(TS, "_worst_past", lambda faces, fa, fb, t_u: 0.5 * t_u)
    monkeypatch.setattr(TS, "_slabs", lambda skin, reach: _spin())
    monkeypatch.setattr(TS, "TRIM_DEADLINE_S", 1.0)
    got, cut, past = TS._over_both(made, made[0], made[0], 1.0)
    assert got is made and not cut and past == pytest.approx(0.5)


def _plate(x0: float, x1: float, z: float = 0.0, y0: float = 0.0, y1: float = 10.0):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.gp import gp_Pln, gp_Pnt

    return BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(0.0, 0.0, z), gp_Pln().Axis().Direction()), x0, x1, y0, y1).Face()


def _joined_edges(faces) -> int:
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing

    sew = BRepBuilderAPI_Sewing(1e-3)
    for f in faces:
        sew.Add(f)
    sew.Perform()
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

    m = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(sew.SewedShape(), TopAbs_EDGE, TopAbs_FACE, m)
    return sum(m.FindFromIndex(i).Size() == 2 for i in range(1, m.Extent() + 1))


def test_surf22_mid_faces_a_wall_apart_are_bridged_and_sew_into_one():
    mids = [_plate(0.0, 10.0), _plate(12.0, 22.0)]  # 2 apart, wall 4
    made, rec = TS._bridges(mids, 4.0)
    assert len(made) == 1 and rec["kinds"] == {"slot": 1}
    k, length, gap = rec["made"][0]
    assert length == pytest.approx(10.0, rel=1e-3) and gap == pytest.approx(2.0, rel=1e-3)
    assert _joined_edges(mids) == 0 and _joined_edges([*mids, made[0]]) == 2  # the bridge sewn to both sides


def test_surf22_a_gap_wider_than_a_wall_is_left():
    assert TS._bridges([_plate(0.0, 10.0), _plate(16.0, 26.0)], 4.0)[0] == []  # 6 apart, wall 4


def _poly(pts):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
    from OCP.gp import gp_Pnt

    poly = BRepBuilderAPI_MakePolygon()
    for p in pts:
        poly.Add(gp_Pnt(*p))
    poly.Close()
    return BRepBuilderAPI_MakeFace(poly.Wire(), True).Face()


def _free_edges(faces, tol) -> int:
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing

    sew = BRepBuilderAPI_Sewing(tol)
    for f in faces:
        sew.Add(f)
    sew.Perform()
    return sew.NbFreeEdges()


@pytest.mark.parametrize(("length", "over", "h"), [(15.0, 0.7, 0.2), (50.0, 2.0, 0.6), (150.0, 3.8, 1.5)])
def test_surf22_a_step_is_cut_back_and_shares_one_seam(length, over, h):
    from meshpipeline.cad import midsurface as ms

    t = 4.15
    a = _poly([(0, 0, 0), (50, 0, 0), (50, length, 0), (0, length, 0)])
    b = _poly([(50, 0, 0), (100, 0, 0), (100 - over, length, h), (50 - over, length, h)])   # over a by 0 to `over`
    assert _free_edges([a, b], TS.JOIN_MIN * t) == 8                  # (as made: no seam)
    made, rec = TS._bridges([a, b], t)
    assert rec["kinds"] == {"step cut back": 1} and rec["mids_from"] == [0, 1] and len(made) == 2, rec
    assert _free_edges(made, TS.JOIN_MIN * t) == 6                    # (one seam: only the sheet's own rim free)
    assert abs(ms._area(made[1])) == pytest.approx(abs(ms._area(b)) - 0.5 * over * length, rel=0.03)


def test_surf22_two_faces_crossing_at_a_shallow_angle_are_no_step():
    a = _poly([(0, 0, 0), (50, 0, 0), (50, 30, 0), (0, 30, 0)])
    b = _poly([(49.8, 0, 0.05), (100, 0, 8.0), (100, 30, 8.0), (49.8, 30, 0.05)])   # a V, 9 degrees: no lap
    _made, rec = TS._bridges([a, b], 4.15)
    assert "step cut back" not in rec["kinds"]


def test_surf22_a_patch_that_does_not_sew_in_its_faces_place_leaves_them_all(monkeypatch):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    frame = _holed(BRepPrimAPI_MakeBox(gp_Pnt(12.0, 12.0, -1.0), 6.0, 6.0, 2.0).Shape())    # a 6 x 6 hole; wall 4
    quads = [_plate(x, x + 3.0, y0=y, y1=y + 3.0) for x in (12.0, 15.0) for y in (12.0, 15.0)]
    real = TS._fill_patch
    # (a patch made, valid, but only over part of the knot: put in, it would leave an L-shaped hole)
    monkeypatch.setattr(TS, "_fill_patch", lambda es, grp, t_u, **kw: (_plate(12.0, 15.0, y0=12.0, y1=18.0), None))
    taken, patches, why, _k = TS._knot_patches([frame, *quads], [1], 4.0)
    assert taken == set() and patches == [], why
    assert any("its faces kept" in w for w in why)
    monkeypatch.setattr(TS, "_fill_patch", real)
    taken, patches, _why, _k = TS._knot_patches([frame, *quads], [1], 4.0)
    assert taken == {1, 2, 3, 4} and len(patches) == 1                # (the right patch: put in)
    assert _free_edges([frame, *patches], 1e-3) == 4                  # (sewn: only the frame's outer rim free)


def test_surf22_a_patch_that_does_not_mesh_is_not_put_in(monkeypatch):
    strip = _plate(0.0, 30.0, y0=10.0, y1=13.0)
    below, above = _plate(0.0, 30.0, y0=8.0, y1=10.0), _plate(0.0, 30.0, y0=13.0, y1=15.0)
    monkeypatch.setattr(TS, "_meshes", lambda face, t_u: False)
    taken, patches, why, _k = TS._knot_patches([strip, below, above], [], 4.0, n_mid=1, slots=[1, 2])
    assert taken == set() and patches == [] and any("did not mesh" in w for w in why), why


def test_surf22_one_edge_against_two_is_cut_at_the_far_vertex_and_bridged_both_ways():
    mids = [_plate(0.0, 10.0, y1=20.0), _plate(12.0, 22.0, y1=10.0), _plate(12.0, 22.0, y0=10.0, y1=20.0)]
    made, rec = TS._bridges(mids, 4.0)
    assert rec["kinds"] == {"one against two": 2} and len(made) == 2
    assert sum(m[1] for m in rec["made"]) == pytest.approx(20.0, rel=1e-3)
    assert _joined_edges([*mids, *made]) >= 4                   # each bridge sewn to both sides


def test_surf22_a_bridge_is_never_a_bow_tie_whichever_way_the_edges_run():
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.TopoDS import TopoDS

    from meshpipeline.cad import midsurface as ms

    a, b = _plate(0.0, 10.0), _plate(12.0, 22.0)
    made, _rec = TS._bridges([a, TopoDS.Face_s(b.Reversed())], 4.0)
    assert len(made) == 1 and BRepCheck_Analyzer(made[0]).IsValid()
    assert abs(ms._area(made[0])) == pytest.approx(20.0, rel=0.02)   # 10 long, 2 across - not half of it


def test_surf22_the_switch_turns_the_bridges_off(monkeypatch):
    monkeypatch.setenv(TS.JOIN_ENV, "0")
    assert not TS._junctions_on()
    monkeypatch.setenv(TS.JOIN_ENV, "1")
    assert TS._junctions_on()


def test_surf22_a_mid_face_lying_over_another_is_cut_back_to_its_edge():
    from collections import Counter

    from meshpipeline.cad import midsurface as ms

    a, b = _plate(0.0, 10.0), _plate(6.0, 20.0, z=0.3)      # 4 mm of b over a, 0.3 apart; wall 4
    faces, src, n = TS._cut_overlaps([a, b], 4.0, Counter())
    assert n == 1 and src == [0, 1] and len(faces) == 2
    lo, hi = ms._box(faces[1])
    assert lo[0] == pytest.approx(10.0, abs=1e-6) and hi[0] == pytest.approx(20.0, abs=1e-6)


def test_surf22_faces_that_only_share_an_edge_are_not_cut():
    from collections import Counter

    faces, _src, n = TS._cut_overlaps([_plate(0.0, 10.0), _plate(10.0, 20.0)], 4.0, Counter())
    assert n == 0 and len(faces) == 2


def _holed(tool):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    cut = BRepAlgoAPI_Cut(_plate(0.0, 30.0, y1=30.0), tool).Shape()
    return TopoDS.Face_s(TopExp_Explorer(cut, TopAbs_FACE).Current())


def test_surf22_a_narrow_loop_that_is_not_round_is_patched_a_round_or_wide_one_is_not():
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    slot = _holed(BRepPrimAPI_MakeBox(gp_Pnt(10.0, 14.0, -1.0), 8.0, 2.0, 2.0).Shape())      # 8 x 2, wall 4
    made, why = TS._notches([slot], 4.0)
    assert len(made) == 1, why
    hole = _holed(BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(15.0, 15.0, -1.0), gp_Dir(0, 0, 1)), 1.5, 2.0).Shape())
    made, why = TS._notches([hole], 4.0)
    assert made == [] and "a small round loop of free edges (a hole)" in why
    wide = _holed(BRepPrimAPI_MakeBox(gp_Pnt(10.0, 12.0, -1.0), 8.0, 6.0, 2.0).Shape())      # 6 across: over a wall
    made, why = TS._notches([wide], 4.0)
    assert made == []


def test_surf22_a_corner_knot_of_small_faces_round_a_notch_patch_is_made_one_patch():
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    from meshpipeline.cad import midsurface as ms

    frame = _holed(BRepPrimAPI_MakeBox(gp_Pnt(12.0, 12.0, -1.0), 6.0, 6.0, 2.0).Shape())    # a 6 x 6 hole; wall 4
    quads = [_plate(x, x + 3.0, y0=y, y1=y + 3.0) for x in (12.0, 15.0) for y in (12.0, 15.0)]
    taken, patches, why = TS._corner_patches([frame, *quads], [1], 4.0)
    assert taken == {1, 2, 3, 4} and len(patches) == 1, why          # the big frame is not taken
    assert abs(ms._area(patches[0])) == pytest.approx(36.0, rel=0.02)
    halves = [_plate(12.0, 15.0, y0=12.0, y1=18.0), _plate(15.0, 18.0, y0=12.0, y1=18.0)]
    taken, patches, _why = TS._corner_patches([frame, *halves], [1], 4.0)
    assert taken == set() and patches == []                           # a patch and one neighbour: left


def test_surf20_a_thin_overrun_is_cut_at_the_skins_rims_with_no_offset_of_a_skin(monkeypatch):
    from meshpipeline.cad import midsurface as ms

    a, b, mid = _plate(0.0, 10.0), _plate(0.0, 9.6, z=4.0), _plate(0.0, 10.0, z=2.0)   # wall 4: 0.1 walls past b
    pieces, after = TS._cut_at_rims([mid], a, b, 4.0)
    assert after <= TS.OVER_WALLS * 4.0
    assert sum(abs(ms._area(g)) for g in pieces) == pytest.approx(96.0, rel=1e-3)

    def no_slab(skin, reach):
        raise ValueError("the skin could not be thickened")

    monkeypatch.setattr(TS, "_slabs", no_slab)                       # (a bend tighter than the slab: no offset)
    got, cut, past = TS._over_both([mid], a, b, 4.0)
    assert cut and past == 0.0 and sum(abs(ms._area(g)) for g in got) == pytest.approx(96.0, rel=1e-3)


def test_surf22_a_narrow_face_with_bridges_along_it_is_made_one_four_sided_face():
    from meshpipeline.cad import midsurface as ms

    strip = _plate(0.0, 30.0, y0=10.0, y1=13.0)                      # 30 x 3, wall 4: a band
    below, above = _plate(0.0, 30.0, y0=8.0, y1=10.0), _plate(0.0, 30.0, y0=13.0, y1=15.0)   # its bridges
    taken, patches, why, kinds = TS._knot_patches([strip, below, above], [], 4.0, n_mid=1, slots=[1, 2])
    assert taken == {0, 1, 2} and kinds == ["band made one face"], why
    assert len(TS._edges_of(patches[0])) == 4 and abs(ms._area(patches[0])) == pytest.approx(210.0, rel=0.02)


def _quad_on(srf, uv):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
    from OCP.BRepLib import BRepLib
    from OCP.GCE2d import GCE2d_MakeSegment
    from OCP.gp import gp_Pnt2d

    mw = BRepBuilderAPI_MakeWire()
    for k in range(len(uv)):
        a, b = uv[k], uv[(k + 1) % len(uv)]
        mw.Add(BRepBuilderAPI_MakeEdge(GCE2d_MakeSegment(gp_Pnt2d(*a), gp_Pnt2d(*b)).Value(), srf).Edge())
    f = BRepBuilderAPI_MakeFace(srf, mw.Wire(), True).Face()
    BRepLib.BuildCurves3d_s(f)
    return f


@pytest.mark.parametrize("d", [0.05, 0.1])
def test_surf20_a_thin_tapering_strip_past_a_slanted_rim_is_cut_off_whole(d):
    from OCP.Geom import Geom_CylindricalSurface
    from OCP.gp import gp_Ax3, gp_Dir, gp_Pnt

    from meshpipeline.cad import midsurface as ms

    t, r = 4.15, 30.0
    ax = gp_Ax3(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1))
    ca, cb, cm = (Geom_CylindricalSurface(ax, x) for x in (r + t, r, r + t / 2))
    a = _quad_on(ca, [(0, 0), (1.0, 0), (1.0, 20), (0, 20)])
    b = _quad_on(cb, [(d * t / r, 0), (1.0, 0), (1.0, 20), (0, 20)])     # its rim on a slant: 0 to d walls short
    m = _quad_on(cm, [(0, 0), (1.0, 0), (1.0, 20), (0, 20)])
    assert TS._worst_past([m], a, b, t) > 0.9 * d * t
    pieces, after = TS._cut_at_rims([m], a, b, t)
    assert after <= TS.OVER_WALLS * t and len(pieces) == 1
    strip = 0.5 * (d * t / r) * (r + t / 2) * 20.0                     # the tapering strip's area
    assert abs(ms._area(pieces[0])) == pytest.approx(abs(ms._area(m)) - strip, rel=2e-3)


def test_surf22_a_loop_whose_patch_fails_is_filled_by_a_fan_with_shared_spokes():
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Pnt

    from meshpipeline.cad import midsurface as ms

    holed = _holed(BRepPrimAPI_MakeBox(gp_Pnt(10.0, 14.0, -1.0), 3.0, 2.0, 2.0).Shape())    # a 3 x 2 notch
    hole = BRepTools.OuterWire_s(holed)
    from OCP.TopAbs import TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    ex = TopExp_Explorer(holed, TopAbs_WIRE)
    while ex.More():
        w = TopoDS.Wire_s(ex.Current())
        if not w.IsSame(hole):
            hole = w
            break
        ex.Next()
    fan = TS._fan(hole, 4.0)
    assert len(fan) == 4 and sum(abs(ms._area(f)) for f in fan) == pytest.approx(6.0, rel=0.02)
    assert _joined_edges([holed, *fan]) == 8                          # (4 rim edges + 4 shared spokes)


@pytest.mark.parametrize("short", [0.05, 0.1, 0.2])
def test_surf20_a_narrow_strip_whose_skins_end_apart_is_never_cut_away(short):
    from meshpipeline.cad import midsurface as ms

    t = 4.15
    # (a groove's 1.5 mm fillet strip: one skin ends that many walls before the other along its long side - cutting
    # the overrun off would take a quarter of the strip and more; whole strips went on the customer part)
    a = _plate(0.0, 40.0, z=0.0, y0=0.0, y1=1.5)
    b = _plate(0.0, 40.0, z=t, y0=0.0, y1=1.5 - short * t)
    mid = _plate(0.0, 40.0, z=t / 2, y0=0.0, y1=1.5)
    got, _cut, _past = TS._over_both([mid], a, b, t)
    kept = sum(abs(ms._area(g)) for g in got)
    assert kept >= (1.0 - TS.RIM_DROP_SHARE) * 60.0 - 1e-6, kept


def test_surf20_the_cut_is_undone_when_it_takes_a_whole_mid_face(monkeypatch):
    t = 4.15
    a, b = _plate(0.0, 40.0), _plate(0.0, 39.0, z=t)
    mids = [_plate(0.0, 40.0, z=t / 2, y1=5.0), _plate(0.0, 40.0, z=t / 2, y0=5.0, y1=10.0)]
    assert TS._cut_took_too_much(mids, [mids[0]], 0.25 * t, t) is not None     # (one left out whole)
    assert TS._cut_took_too_much(mids, mids, 0.25 * t, t) is None


@pytest.mark.parametrize(("gap0", "gap1"), [(0.05, 0.05), (0.1, 0.1), (0.2, 0.2), (0.0, 0.2)])
def test_surf22_a_near_coincident_seam_is_made_one(gap0, gap1):
    t = 4.15
    # (two mid-faces of different pairs meeting along 100 mm, their edges gap0 to gap1 mm apart: more than the
    # part's sewing tolerance, so never sewn - the customer part had about 1,100 mm of such seams)
    a = _poly([(0, 0, 0), (50, 0, 0), (50, 100, 0), (0, 100, 0)])
    b = _poly([(50 + gap0, 0, 0), (100, 0, 0), (100, 100, 0), (50 + gap1, 100, 0)])
    assert _free_edges([a, b], 0.042) == 8
    made, rec = TS._bridges([a, b], t)
    assert rec["kinds"].get("seam made one") == 1 and len(made) == 2, rec
    assert _free_edges(made, 1e-4 * t) == 6                         # (one seam, shared: only the outline free)


def test_surf22_side_by_side_runs_split_at_different_places_get_one_strip(monkeypatch):
    monkeypatch.setattr(TS, "SIDE", True)
    t = 4.15
    # (a floor's mid-face and a wall's meeting round a corner 2 mm apart each way, the floor split at y = 40 and the
    # wall at y = 70: no edge faces one whole edge of the other - the look-alike's 240 mm wall-to-floor slit)
    floor = [_poly([(0, 0, 0), (50, 0, 0), (50, 40, 0), (0, 40, 0)]),
             _poly([(0, 40, 0), (50, 40, 0), (50, 100, 0), (0, 100, 0)])]
    wall = [_poly([(52, 0, 2), (52, 70, 2), (52, 70, 50), (52, 0, 50)]),
            _poly([(52, 70, 2), (52, 100, 2), (52, 100, 50), (52, 70, 50)])]
    made, rec = TS._bridges([*floor, *wall], t)
    assert rec["kinds"].get("side by side") == 1, rec
    floor_ = TS.JOIN_MIN * t
    assert TS._free_length(made, floor_) < TS._free_length([*floor, *wall], floor_) - 180.0


def test_surf23_a_pair_that_lost_its_mid_face_goes_back_to_its_makers_and_says_which_step():
    t = 4.15
    # (two pairs' mid-faces as their makers gave them; the model then lost all of the second - a narrow strip - and
    # kept the first)
    wide = _plate(0.0, 40.0, z=t / 2, y1=30.0)
    strip = _plate(40.0, 41.5, z=t / 2, y1=30.0)
    got = TS.Skins(thickness_mm=t)
    got.pairs = [TS.Pair(0, 1, t, 0.0, 1), TS.Pair(2, 3, t, 0.0, 1)]
    got.mids, got.mid_t_mm, got.mid_pair = [wide], [t], [0]
    snaps = {"the cut to where both skins are": ([wide], [0])}
    TS._kept(got, {0: [wide], 1: [strip]}, snaps, t)
    assert got.restored == {1: "the cut to where both skins are"}
    assert got.mid_pair.count(1) == 1 and len(got.mids) == 2
    assert got.summary()["mids_put_back"] == 1


def test_surf23_a_pair_that_kept_its_mid_face_is_left_as_it_is():
    t = 4.15
    wide = _plate(0.0, 40.0, z=t / 2, y1=30.0)
    got = TS.Skins(thickness_mm=t)
    got.pairs = [TS.Pair(0, 1, t, 0.0, 1)]
    halves = [_plate(0.0, 20.0, z=t / 2, y1=30.0), _plate(20.0, 40.0, z=t / 2, y1=30.0)]
    got.mids, got.mid_t_mm, got.mid_pair = list(halves), [t, t], [0, 0]
    TS._kept(got, {0: [wide]}, {}, t)
    assert got.restored == {} and len(got.mids) == 2


def test_surf23_a_narrow_strip_is_not_kept_by_the_neighbours_either_side_of_it():
    t = 4.15
    # (a 1 mm strip between two wide mid-faces, lost: every point of it lies within a tenth of a wall of a
    # neighbour's EDGE - beside it, not over it)
    left, strip, right = (_plate(0.0, 40.0, z=t / 2, y1=30.0), _plate(40.0, 41.0, z=t / 2, y1=30.0),
                          _plate(41.0, 80.0, z=t / 2, y1=30.0))
    got = TS.Skins(thickness_mm=t)
    got.pairs = [TS.Pair(0, 1, t, 0.0, 1), TS.Pair(2, 3, t, 0.0, 1), TS.Pair(4, 5, t, 0.0, 1)]
    got.mids, got.mid_t_mm, got.mid_pair = [left, right], [t, t], [0, 2]
    TS._kept(got, {0: [left], 1: [strip], 2: [right]}, {}, t)
    assert set(got.restored) == {1}
    assert got.mid_pair.count(1) == 1


def test_surf23_a_mid_face_cut_back_where_it_lay_over_another_pairs_is_kept():
    t = 4.15
    # (pair 1's mid-face lay 0.5 mm over pair 0's - the junctions cut it back there: nothing of the sheet is lost)
    under = _plate(0.0, 40.0, z=t / 2, y1=30.0)
    over = _plate(10.0, 30.0, z=t / 2 + 0.5, y1=30.0)
    got = TS.Skins(thickness_mm=t)
    got.pairs = [TS.Pair(0, 1, t, 0.0, 1), TS.Pair(2, 3, t, 0.0, 1)]
    got.mids, got.mid_t_mm, got.mid_pair = [under], [t], [0]
    TS._kept(got, {0: [under], 1: [over]}, {}, t)
    assert got.restored == {} and len(got.mids) == 1


def test_surf23_the_makers_bar_never_leaves_a_pair_with_nothing(monkeypatch):
    from meshpipeline.cad import midsurface as ms

    t = 4.15
    fa, fb = _plate(0.0, 40.0, y1=30.0), _plate(0.0, 40.0, z=t, y1=30.0)
    lens = _plate(10.0, 12.0, z=t / 2, y0=10.0, y1=12.0)              # (4 mm2 of a 1,200 mm2 pair: under the bar)
    bigger = _plate(10.0, 15.0, z=t / 2, y0=10.0, y1=12.0)            # (10 mm2: still under it)
    monkeypatch.setattr(TS, "OVERLAP_TRIM", False)
    monkeypatch.setattr(ms, "offset_skins", lambda a, b: False)
    monkeypatch.setattr(ms, "overlap", lambda a, b, fuzzy: [lens])
    monkeypatch.setattr(ms, "fitted_mid_refined", lambda *a, **k: ([bigger], None))

    def broken(*_a):
        raise RuntimeError("no")

    monkeypatch.setattr(TS, "_half_offset_whole", broken)
    told: dict = {}
    got = TS._mid_of(fa, fb, t, told)
    assert len(got) == 1 and ms._area(got[0]) == pytest.approx(10.0)
    assert [w.split(" ")[0] for _n, _a, w in told["tries"]] == ["under", "under", "failed", "kept"]


def test_surf23_putting_a_pair_back_keeps_the_bridges_marked_with_it():
    t = 4.15
    # (pair 1's strip lost; a bridge the junctions made elsewhere carries pair 1's mark: it stays)
    wide = _plate(0.0, 40.0, z=t / 2, y1=30.0)
    strip = _plate(40.0, 41.5, z=t / 2, y1=30.0)
    bridge = _plate(100.0, 110.0, z=t / 2, y1=30.0)
    got = TS.Skins(thickness_mm=t)
    got.pairs = [TS.Pair(0, 1, t, 0.0, 1), TS.Pair(2, 3, t, 0.0, 1)]
    got.mids, got.mid_t_mm, got.mid_pair = [wide, bridge], [t, t], [0, 1]
    TS._kept(got, {0: [wide], 1: [strip]}, {}, t)
    assert set(got.restored) == {1}
    assert got.mid_pair.count(1) == 2 and any(f.IsSame(bridge) for f in got.mids)


def test_surf23_a_maker_face_under_an_element_is_not_put_back_alone():
    t = 4.15
    wide = _plate(0.0, 40.0, z=t / 2, y1=30.0)
    sliver = _plate(40.0, 41.0, z=t / 2, y1=3.0)                      # (3 mm2: under a wall squared, 17 mm2)
    got = TS.Skins(thickness_mm=t)
    got.pairs = [TS.Pair(0, 1, t, 0.0, 1), TS.Pair(2, 3, t, 0.0, 1)]
    got.mids, got.mid_t_mm, got.mid_pair = [wide], [t], [0]
    TS._kept(got, {0: [wide], 1: [sliver]}, {}, t)
    assert got.restored == {} and len(got.mids) == 1


def test_surf23_a_pair_the_cut_took_is_put_back_cut_gently_at_the_rim():
    t = 4.15
    # (skins 40 mm long, the maker's mid-face running 2 mm past both at x = 40; the cut took most of it)
    fa, fb = _plate(0.0, 40.0, y1=30.0), _plate(0.0, 40.0, z=t, y1=30.0)
    made = _plate(0.0, 42.0, z=t / 2, y1=30.0)
    scrap = _plate(0.0, 8.0, z=t / 2, y1=30.0)
    got = TS.Skins(thickness_mm=t)
    got.pairs = [TS.Pair(0, 1, t, 0.0, 1)]
    got.mids, got.mid_t_mm, got.mid_pair = [scrap], [t], [0]
    snaps = {"the cut to where both skins are": ([scrap], [0])}
    TS._kept(got, {0: [made]}, snaps, t, recut=lambda i, fs: TS._gentle_cut(fs, fa, fb, t))
    from meshpipeline.cad import midsurface as ms

    assert got.restored == {0: "the cut to where both skins are"}
    assert sum(ms._area(f) for f in got.mids) == pytest.approx(40.0 * 30.0, rel=1e-3)   # (the 2 mm overrun left out)


def test_surf23_a_put_back_cut_takes_the_whole_overrun_but_never_the_body():
    from meshpipeline.cad import midsurface as ms

    t = 4.15
    # (the maker's face runs 15 mm past both skins - more than a sliver: the overrun goes, the 40 mm body stays)
    fa, fb = _plate(0.0, 40.0, y1=30.0), _plate(0.0, 40.0, z=t, y1=30.0)
    made = _plate(0.0, 55.0, z=t / 2, y1=30.0)
    cut, why = TS._gentle_cut([made], fa, fb, t)
    assert cut is not None and why.startswith("the overrun only"), why
    assert sum(ms._area(f) for f in cut) == pytest.approx(40.0 * 30.0, rel=1e-3)


def test_surf23_a_put_back_piece_that_shares_no_edge_is_dropped_when_a_sliver():
    from meshpipeline.cad import midsurface as ms

    t = 4.15
    # (a pair put back as a body joined to its neighbour and a 60 mm2 scrap 10 mm off anything: the scrap goes)
    wide = _plate(0.0, 40.0, z=t / 2, y1=30.0)
    body, scrap = _plate(40.0, 60.0, z=t / 2, y1=30.0), _plate(70.0, 72.0, z=t / 2, y1=30.0)
    got = TS._put_back_checked(1, [body, scrap], 660.0, [wide], [0], [ms._box(wide)], t, 1.0)
    assert len(got) == 1 and got[0].IsSame(body)


@pytest.mark.parametrize("x1", [96.0, 80.0, 50.0])
def test_surf23_the_share_kept_reads_the_area_kept(x1):
    from meshpipeline.cad import midsurface as ms

    t = 4.15
    # (a flat 100 x 40 face meshes as two triangles: read by their middles, a cut keeping 96% read as 100% or 50%)
    made, cut = _plate(0.0, 100.0, y1=40.0), _plate(0.0, x1, y1=40.0)
    P, W = TS._kept_points([made], t)
    share = W[TS._hits(P, [cut], [ms._box(cut)], TS.KEPT_WALLS * t)].sum() / W.sum()
    assert share == pytest.approx(x1 / 100.0, abs=0.05)


def test_surf23_a_pair_the_holes_took_is_put_back_before_the_junctions_join_it(monkeypatch):
    t = 4.0
    # (two pairs side by side; rounding the holes loses the second pair's mid-face. It must be back in the model
    # when the junctions run, so they split, snap and bridge it like the rest - put back after them, its edges were
    # not the ones its neighbours were joined to)
    faces = [_plate(0.0, 40.0, y1=30.0), _plate(0.0, 40.0, z=t, y1=30.0),
             _plate(40.0, 80.0, y1=30.0), _plate(40.0, 80.0, z=t, y1=30.0)]
    got = TS.Skins(thickness_mm=t)
    got.pairs = [TS.Pair(0, 1, t, 0.0, 1), TS.Pair(2, 3, t, 0.0, 1)]

    def lose_second(_faces, g, mm_per_unit):
        keep = [k for k, i in enumerate(g.mid_pair) if i != 1]
        g.mids = [g.mids[k] for k in keep]
        g.mid_t_mm = [g.mid_t_mm[k] for k in keep]
        g.mid_pair = [g.mid_pair[k] for k in keep]
        return 0

    seen: list = []

    def junctions(mids, t_u):
        seen.append(len(mids))
        return [], {}

    monkeypatch.setattr(TS, "_CHILD", [True])
    monkeypatch.setattr(TS, "round_holes", lose_second)
    monkeypatch.setattr(TS, "_bridges_kept", junctions)
    monkeypatch.setattr(TS, "_junctions_on", lambda: True)
    TS.mid_surface(faces, got, mm_per_unit=1.0)
    assert got.restored == {1: "rounding the holes on slopes"}
    assert seen and seen[0] == len(got.mids) and 1 in got.mid_pair
    assert len(seen) == 1                            # (nothing taken by the junctions: they ran once)


def test_surf23_a_pair_the_junctions_took_is_put_back_and_the_junctions_run_again(monkeypatch):
    t = 4.0
    faces = [_plate(0.0, 40.0, y1=30.0), _plate(0.0, 40.0, z=t, y1=30.0),
             _plate(40.0, 80.0, y1=30.0), _plate(40.0, 80.0, z=t, y1=30.0)]
    got = TS.Skins(thickness_mm=t)
    got.pairs = [TS.Pair(0, 1, t, 0.0, 1), TS.Pair(2, 3, t, 0.0, 1)]
    seen: list = []

    def junctions(mids, t_u):
        seen.append(len(mids))
        if len(seen) == 1:                           # (the first run cuts the second pair's face away whole)
            return [mids[0]], {"mids_from": [0]}
        return list(mids), {"mids_from": list(range(len(mids)))}

    monkeypatch.setattr(TS, "_CHILD", [True])
    monkeypatch.setattr(TS, "ROUND_HOLES", False)
    monkeypatch.setattr(TS, "_bridges_kept", junctions)
    monkeypatch.setattr(TS, "_junctions_on", lambda: True)
    TS.mid_surface(faces, got, mm_per_unit=1.0)
    assert set(got.restored) == {1}
    assert len(seen) == 2 and seen[1] == 2 and sorted(got.mid_pair) == [0, 1]


def test_surf25_the_model_says_its_faces_after_each_step_and_why_each_is_its_own(monkeypatch, caplog):
    import logging

    t = 4.0
    faces = [_plate(0.0, 40.0, y1=30.0), _plate(0.0, 40.0, z=t, y1=30.0),
             _plate(40.0, 80.0, y1=30.0), _plate(40.0, 80.0, z=t, y1=30.0)]
    got = TS.Skins(thickness_mm=t)
    got.pairs = [TS.Pair(0, 1, t, 0.0, 1), TS.Pair(2, 3, t, 0.0, 1)]
    bridge = _plate(80.0, 81.0, z=t / 2, y1=30.0)

    def junctions(mids, t_u):
        # (the first mid-face cut in two by the junctions, one bridge made)
        a, b = _plate(0.0, 20.0, z=t / 2, y1=30.0), _plate(20.0, 40.0, z=t / 2, y1=30.0)
        return [a, b, mids[1], bridge], {"mids_from": [0, 0, 1], "made": [(1, 30.0, 1.0)], "kinds": {"slot": 1},
                                         "kind_of": ["slot"], "counts": [("steps cut back", 3), ("slots and wedges", 4)]}

    monkeypatch.setattr(TS, "_CHILD", [True])
    monkeypatch.setattr(TS, "ROUND_HOLES", False)
    monkeypatch.setattr(TS, "_bridges_kept", junctions)
    monkeypatch.setattr(TS, "_junctions_on", lambda: True)
    with caplog.at_level(logging.WARNING, logger=TS.logger.name):
        TS.mid_surface(faces, got, mm_per_unit=1.0)
    steps = dict(got.counts)
    assert steps["makers"] == 2 and steps["junctions: slots and wedges"] == 4 and steps["the model's end"] == 4
    assert len(got.mid_why) == 4
    assert "one of 2 pieces the junctions cut it into" in got.mid_why[0]
    assert got.mid_why[3] == "a junction's own face (slot)"
    text = caplog.text
    assert "faces by step - makers 2" in text and "(2.00 x the makers')" in text
    assert "the model's faces - face | pair | area mm2 | narrowest mm | why its own face; 4 faces" in text


def _split_plate(x_cut: float = 20.0):
    """A 40 x 30 plate cut in two at x = x_cut: two faces on one surface sharing that edge."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
    from OCP.TopTools import TopTools_ListOfShape

    plate = _plate(0.0, 40.0, z=2.0, y1=30.0)
    wall = _poly([(x_cut, -5, -5), (x_cut, 35, -5), (x_cut, 35, 10), (x_cut, -5, 10)])
    sp = BRepAlgoAPI_Splitter()
    a, t_ = TopTools_ListOfShape(), TopTools_ListOfShape()
    a.Append(plate)
    t_.Append(wall)
    sp.SetArguments(a)
    sp.SetTools(t_)
    sp.Build()
    from meshpipeline.cad import midsurface as ms

    return ms._faces(sp.Shape())


def _got_of(faces, src):
    got = TS.Skins(thickness_mm=4.0)
    got.pairs = [TS.Pair(0, 1, 4.0, 0.0, 1)]
    got.mids, got.mid_t_mm, got.mid_pair = list(faces), [4.0] * len(faces), [0] * len(faces)
    got.mid_why, got.mid_src = ["piece"] * len(faces), list(src)
    return got


def test_surf25b_pieces_of_one_maker_face_are_made_one_again():
    from meshpipeline.cad import midsurface as ms

    pieces = _split_plate()
    assert len(pieces) == 2
    got = _got_of(pieces, [0, 0])
    assert TS._merge_back(got, 4.0) == 1
    assert len(got.mids) == 1 and ms._area(got.mids[0]) == pytest.approx(1200.0)
    assert "made one again" in got.mid_why[0]


def test_surf25b_pieces_stay_apart_where_another_face_is_built_to_their_edge():
    pieces = _split_plate()
    # (a bridge whose edge lies along the cut: x = 20, rising off the plate)
    bridge = _poly([(20, 0, 2), (20, 30, 2), (20, 30, 8), (20, 0, 8)])
    got = _got_of([*pieces, bridge], [0, 0, -1])
    assert TS._merge_back(got, 4.0) == 0 and len(got.mids) == 3


def test_surf25b_pieces_of_different_maker_faces_stay_apart():
    got = _got_of(_split_plate(), [0, 1])
    assert TS._merge_back(got, 4.0) == 0 and len(got.mids) == 2
