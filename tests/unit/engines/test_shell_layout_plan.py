"""SHMESH-181: the layout plan - ids, wishes, the report measured on a mesh, and plan=None changing nothing."""
from __future__ import annotations

import math

import numpy as np
import pytest

from meshpipeline.engines.gmsh import shell_layout as SL


@pytest.fixture(autouse=True)
def _clean():
    SL.end()
    yield
    SL.end()


def _plate_brep(tmp_path, r=5.0):
    """A 60 x 40 plate with one round hole of radius r at (20, 20), as a .brep (gmsh's OCC kernel, no mesh)."""
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize(["-noenv"], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("plate")
        occ = gmsh.model.occ
        rect = occ.addRectangle(0, 0, 0, 60, 40)
        disk = occ.addDisk(20, 20, 0, r, r)
        occ.cut([(2, rect)], [(2, disk)])
        occ.synchronize()
        path = tmp_path / "plate.brep"
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    return path


def _ring_mesh(n=16, r=5.0, rows=2, width=4.0, centre=(20.0, 20.0)):
    """A structured ring of `rows` rows of n quads round the hole (no other elements)."""
    xyz, Q = [], []
    radii = [r + width * j / rows for j in range(rows + 1)]
    for rad in radii:
        for i in range(n):
            a = 2 * math.pi * i / n
            xyz.append((centre[0] + rad * math.cos(a), centre[1] + rad * math.sin(a), 0.0))
    for j in range(rows):
        for i in range(n):
            a, b = j * n + i, j * n + (i + 1) % n
            Q.append((a, b, b + n, a + n))

    class M:
        pass

    m = M()
    m.xyz = np.asarray(xyz, dtype=float)
    m.quads = np.asarray(Q, dtype=np.int64)
    m.trias = np.zeros((0, 3), dtype=np.int64)
    return m


def test_no_plan_is_no_plan(tmp_path):
    SL.begin(None, tmp_path / "none.brep", 1.0)
    assert not SL.active()
    assert SL.hole_wish(np.zeros(3), 1.0) is None
    assert SL.face_mapped(1) is None
    assert SL.free_faces({1: 0}) == set()
    assert SL.apply_face_sizes([{"size_mm": 3.0}]) is None
    assert SL.report(None, None) is None


def test_index_ids_are_stable(tmp_path):
    p = _plate_brep(tmp_path)
    a, b = SL.build_index(p), SL.build_index(p)
    assert [f["id"] for f in a["faces"]] == ["F1"]
    assert [h["id"] for h in a["holes"]] == ["H1"]
    h = a["holes"][0]
    assert h["shape"] == "round" and abs(h["r"] - 5.0) < 0.05
    assert np.allclose(h["centre"][:2], (20.0, 20.0), atol=0.05)
    assert [e["id"] for e in a["edges"]] == [e["id"] for e in b["edges"]]
    assert sum(e["free"] for e in a["edges"]) == len(a["edges"])      # one face: every edge free
    assert a["faces"][0]["sides"] is None                             # a hole: not four-sided


def test_report_measures_rings_and_count(tmp_path):
    p = _plate_brep(tmp_path)
    plan = {"holes": {"h1": {"rings": 2, "count": 16, "ring_mm": 4.0}}, "holes_typo": {}}
    SL.begin(plan, p, 1.0)
    assert SL.active()
    rep = SL.report(_ring_mesh(), plan)
    got = {(e["id"], e["field"]): e for e in rep["entries"]}
    assert got[("H1", "count")]["status"] == "met" and got[("H1", "count")]["got"] == 16
    assert got[("H1", "rings")]["status"] == "met" and got[("H1", "rings")]["got"] == 2
    assert got[("H1", "ring_mm")]["status"] == "met"
    rep3 = SL.report(_ring_mesh(rows=1), {"holes": {"H1": {"rings": 3}}})
    e = rep3["entries"][0]
    assert e["status"] == "changed" and e["got"] == 1 and e["why"]


def test_unknown_ids_said(tmp_path):
    p = _plate_brep(tmp_path)
    plan = {"holes": {"H9": {"rings": 1}}, "sides": {"E99": 8}, "faces": {"F7": {"size_mm": 2.0}},
            "strips": {"F1": {"rows": 3}}}
    SL.begin(plan, p, 1.0)
    rep = SL.report(_ring_mesh(), plan)
    assert {e["status"] for e in rep["entries"]} == {"unknown id"}
    assert rep["not_possible"] == 4


def test_side_count_measured(tmp_path):
    p = _plate_brep(tmp_path)
    SL.begin({"sides": {}}, p, 1.0)
    idx = SL._NOW["index"]
    circle = next(e for e in idx["edges"] if e["closed"])          # (gmsh's disk: an ellipse of equal radii)
    plan = {"sides": {circle["id"]: 16}}
    SL.begin(plan, p, 1.0)
    rep = SL.report(_ring_mesh(n=16), plan)
    assert rep["entries"][0]["status"] == "met" and rep["entries"][0]["got"] == 16
    rep = SL.report(_ring_mesh(n=12), plan)
    assert rep["entries"][0]["status"] == "changed" and rep["entries"][0]["got"] == 12


def test_washer_wish_rules():
    SL._NOW.update(plan=SL.normalise({"holes": {"H1": {}}}), notes=[])
    n, rows, ratio = SL.washer_wish("H1", {"count": 13, "rings": 3}, 5.0, 16, 1, 1.6)
    assert n == 14 and rows == 3
    assert abs(ratio - (1.0 + 3 * 0.6 * 5.0 / 1 / 5.0)) < 1e-9        # each row as wide as the mesher's own row
    assert any(x["field"] == "count" and x["status"] == "changed" for x in SL.take_notes())
    n, rows, ratio = SL.washer_wish("H1", {"rings": 2, "ring_mm": 2.5}, 5.0, 16, 1, 1.6)
    assert (n, rows) == (16, 2) and abs(ratio - 1.5) < 1e-9
    n, rows, ratio = SL.washer_wish("H1", {"rings": 0}, 5.0, 16, 1, 1.6)
    assert (n, rows, ratio) == (16, 1, 1.6)
    assert SL.take_notes()[0]["status"] == "not possible"


def test_side_spread_even():
    assert SL._spread(10, [1.0, 1.0], even=True) == [6, 4] or SL._spread(10, [1.0, 1.0], even=True) == [4, 6]
    assert all(k % 2 == 0 for k in SL._spread(14, [3.0, 1.0, 1.0], even=True))
    assert sum(SL._spread(14, [3.0, 1.0, 1.0], even=True)) == 14


def test_mesh_shell_without_plan_takes_todays_path(monkeypatch):
    from meshpipeline.engines.gmsh import shell_adapter as SA

    seen = {}

    def entry(brep, record, **kw):
        seen.update(kw, active=SL.active())
        return "mesh", {"a": 1}

    monkeypatch.setattr(SA, "_mesh_shell_entry", entry)
    out = SA.mesh_shell("x.brep", {}, mm_per_unit=1.0, requirements={"r": 1})
    assert out == ("mesh", {"a": 1})
    assert seen["active"] is False and "plan" not in seen and seen["requirements"] == {"r": 1}


def test_mesh_shell_with_plan_reports(monkeypatch, tmp_path):
    from meshpipeline.engines.gmsh import shell_adapter as SA

    p = _plate_brep(tmp_path)
    plan = {"holes": {"H1": {"rings": 2, "count": 16}}}

    def entry(brep, record, **kw):
        assert SL.active()
        return _ring_mesh(), {"layout_notes": []}

    monkeypatch.setattr(SA, "_mesh_shell_entry", entry)
    _mesh, applied = SA.mesh_shell(p, {}, plan=plan)
    assert applied["layout"]["met"] == 2 and "layout_notes" not in applied
    assert not SL.active()


def test_judge_weighs_plan_after_hard_gates():
    from meshpipeline.engines.gmsh import shell_adapter as SA

    base = {"invalid": 0, "solver_past": 0, "outer_past": 0, "elements": 1000, "trias": 0, "knots": 0,
            "irregular_per100": 1.0}
    a = {**base, "plan_met": 3, "trias": 5}
    b = {**base, "plan_met": 1}
    assert SA._judge_better(a, b) == "more of the layout plan kept"
    assert SA._judge_better({**a, "solver_past": 2}, b) is None


def _washer(n=12, rows=3, R=9.0, r=5.0):
    from meshpipeline.engines.gmsh import shell_structured as ST

    z = np.zeros(3)
    return ST.Washer(face=1, owner=0, hole=[1], centre=z, normal=np.array([0.0, 0.0, 1.0]),
                     xaxis=np.array([1.0, 0.0, 0.0]), r=r, R=R, n=n, rows=rows, out_mm=2 * math.pi * R / n,
                     info={"layout": "H1"})


def test_a_wished_washer_short_of_room_keeps_the_rings_that_fit():
    from meshpipeline.engines.gmsh import shell_structured as ST

    w = _washer()
    lay = (12, 1, 1.5, [], False, ())
    room = ST._wish_room(w, lay, 6.8, 50.0, [w], 1.0)       # 1.8 room: rows no thinner than 2.618/3 -> 2 fit
    assert room == pytest.approx(6.8) and w.R == pytest.approx(6.8) and w.rows == 2
    assert "room for 2 rings only" in w.info["layout_rows"]


def test_a_wished_washer_with_no_room_goes_back_to_the_mesher_s_own():
    from meshpipeline.engines.gmsh import shell_structured as ST

    w = _washer()
    lay = (16, 1, 1.4, [], False, ())
    ST._wish_room(w, lay, 5.2, 50.0, [w], 1.0)              # under WASHER_SHRUNK: the default washer back
    assert (w.n, w.rows) == (16, 1) and w.R == pytest.approx(7.0)
    assert "the mesher's own washer" in w.info["layout_back"]
    SL._NOW["plan"] = {"holes": {"H1": {"rings": 3}}, "strips": {}, "sides": {}, "faces": {}}
    SL.reset_notes()
    SL.washer_after("H1", w.info, w)
    got = SL.take_notes()
    assert got and got[0]["status"] == "not possible"


def _washers_on(brep, size: float, limits: dict | None = None):
    gmsh = pytest.importorskip("gmsh")
    from meshpipeline.engines.gmsh import shell_structured as ST

    gmsh.initialize(["-noenv"], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("w")
        gmsh.model.occ.importShapes(str(brep), highestDimOnly=False)
        gmsh.model.occ.synchronize()
        tag_of = {int(t): 0 for _d, t in gmsh.model.getEntities(2)}
        ws, _skipped, lines = ST.plan_washers(gmsh, tag_of, dict.fromkeys(tag_of, size), lambda r_mm, k: size, 1.0,
                                              across=ST.WASHER_ACROSS_USER)
    finally:
        gmsh.finalize()
    return ws, lines


def test_a_hole_past_the_washer_limit_is_ringed_when_the_plan_asks(tmp_path):
    """SHMESH-184: the washer limit (6 sizes across under the user's size) is the mesher's default; a plan's wish rings
    a 20 mm hole at a 3 mm size, its rows held inside the user's aspect limit."""
    brep = _plate_brep(tmp_path, r=10.0)
    ws, lines = _washers_on(brep, 3.0)
    # (no plan: no washer, or SHMESH-145's ring along its rim in its place - never a planned washer)
    assert all(w.info.get("shape") == "loop" for w in ws)
    assert "larger than the washer limit" in (lines[0].get("why") or lines[0].get("loop_ring_for") or "")
    SL.begin({"holes": {"H1": {"rings": 2, "ring_mm": 6.0, "count": 20}}}, brep, 1.0, {"aspect": 3.0})
    ws, lines = _washers_on(brep, 3.0)
    assert len(ws) == 1 and ws[0].rows == 2 and ws[0].info.get("layout") == "H1"
    assert "wished" in ws[0].info["over_limit_wished"]
    w = ws[0]
    width = (w.R - w.r) / w.rows
    assert 2 * math.pi * w.R / w.n <= SL.ASPECT_MARGIN * 3.0 * width + 1e-9     # each row inside the aspect limit


def _two_panels_brep(tmp_path):
    """Two 40 x 20 four-sided panels side by side (sewn), as a .brep: a count on one long side runs across both."""
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize(["-noenv"], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("panels")
        occ = gmsh.model.occ
        a = occ.addRectangle(0, 0, 0, 40, 20)
        b = occ.addRectangle(0, 20, 0, 40, 20)
        occ.fragment([(2, a)], [(2, b)])
        occ.synchronize()
        path = tmp_path / "panels.brep"
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    return path


def _long_edge(idx) -> str:
    return next(e["id"] for e in idx["edges"] if not e["degenerate"] and abs(e["length"] - 40.0) < 1e-6)


@pytest.mark.parametrize("mapped, want, got", [(False, 16, 18), (False, 18, 18), (True, 16, 16)])
def test_a_side_count_is_one_the_quad_mesher_keeps(tmp_path, mapped, want, got):
    gmsh = pytest.importorskip("gmsh")
    brep = _two_panels_brep(tmp_path)
    eid = _long_edge(SL.build_index(brep))
    plan = {"sides": {eid: want}}
    if mapped:
        plan["faces"] = {"F1": {"mapped": True}, "F2": {"mapped": True}}
    SL.begin(plan, brep, 1.0)
    gmsh.initialize(["-noenv"], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.importShapes(str(brep))
        gmsh.model.occ.synchronize()
        hold: dict[int, int] = {}
        SL.hold_sides(gmsh, hold)
        long_c = [c for c in hold if abs(gmsh.model.occ.getMass(1, c) - 40.0) < 1e-6]
    finally:
        gmsh.finalize()
    # every long side of the run (the three 40 mm sides) takes the one count
    assert len(long_c) == 3 and {hold[c] for c in long_c} == {got}
    assert SL.held_curves() == hold
    notes = SL.take_notes()
    if got != want:
        assert any("2 more than a multiple of 4" in n["why"] and n["value"] == got for n in notes)
    else:
        assert not [n for n in notes if n["kind"] == "sides"]


def test_limits_of_reads_the_outer_aspect_and_shortest_edge():
    req = {"sizes": {"min_edge_mm": 2.5}, "limits": [
        {"measure": "aspect_ratio", "op": "<=", "target": 4.0, "outer": 6.0},
        {"measure": "warpage", "op": "<=", "target": 15.0, "outer": 30.0}]}
    assert SL.limits_of(req) == {"aspect": 6.0, "min_edge_mm": 2.5}
    assert SL.limits_of(None) == {"aspect": None, "min_edge_mm": None}


def test_a_ring_wish_is_held_inside_the_users_limits(tmp_path):
    SL.begin(None, tmp_path / "none.brep", 1.0, limits={"aspect": 6.0, "min_edge_mm": 2.5})
    # a 1 mm ring round a 10 mm radius hole: under the shortest edge - widened to 2.5 mm
    n, rws, rat = SL.washer_wish("H1", {"rings": 1, "ring_mm": 1.0, "count": 8}, 10.0, 16, 1, 1.3)
    assert rws == 1 and abs((rat - 1) * 10.0 - 2.5) < 1e-9
    # 8 round a 12.5 mm outer rim: rows 9.8 mm long, 2.5 mm wide (3.9 < 5.1) - the count stands
    assert n == 8
    # 4 round: rows 19.6 mm long over 2.5 mm (7.9) - raised to keep inside 0.85 x 6
    n, _r, rat = SL.washer_wish("H2", {"rings": 1, "ring_mm": 2.5, "count": 4}, 10.0, 16, 1, 1.3)
    assert n % 2 == 0 and 2 * math.pi * rat * 10.0 / n <= 0.85 * 6.0 * 2.5 + 1e-9
    notes = SL.take_notes()
    assert any(x["id"] == "H1" and x["field"] == "ring_mm" and "shortest edge" in x["why"] for x in notes)
    assert any(x["id"] == "H2" and x["field"] == "count" and "aspect limit" in x["why"] for x in notes)
    # rows far wider than the rim's elements are long: fewer round
    n, _r, _rat = SL.washer_wish("H3", {"rings": 1, "ring_mm": 20.0, "count": 64}, 5.0, 16, 1, 1.3)
    assert 20.0 <= 0.85 * 6.0 * 2 * math.pi * 5.0 / n + 1e-9 and n < 64


def _annulus_brep(tmp_path, r=10.0, ro=12.0):
    """A 60 x 40 plate with a round hole of radius r at (20, 20) and a circle of radius ro about it drawn on it (the
    plate cut into an annulus round the hole and the rest), as a .brep."""
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize(["-noenv"], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("annulus")
        occ = gmsh.model.occ
        rect = occ.addRectangle(0, 0, 0, 60, 40)
        disk = occ.addDisk(20, 20, 0, r, r)
        plate, _m = occ.cut([(2, rect)], [(2, disk)])
        occ.fragment(plate, [(1, occ.addCircle(20, 20, 0, ro))])
        occ.synchronize()
        path = tmp_path / "annulus.brep"
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    return path


def test_a_hole_in_a_narrow_annulus_takes_rings_out_to_its_circle(tmp_path, monkeypatch):
    """SHMESH-185: a wished ring that would end a strip too thin for a row inside the circle round its hole (on a real
    part: 2 rings of 22 round a 20 mm hole, 2.3 mm short of its face's round edge, then a full circle of triangles) takes
    its rows out to that circle, its count the circle's at the face's size; the plan's wish is amended to it, said.
    A circle a row or more beyond the ring keeps the drawn ring."""
    from meshpipeline.engines.gmsh import shell_structured as ST

    monkeypatch.setattr(ST, "FILL_ANNULUS", True)      # (off by default: see FILL_ANNULUS)
    brep = _annulus_brep(tmp_path, ro=17.0)
    SL.begin({"holes": {"H1": {"rings": 2, "ring_mm": 5.72, "count": 22}}}, brep, 1.0, {"aspect": 4.0})
    ws, _lines = _washers_on(brep, 3.0)
    assert len(ws) == 1 and ws[0].fill and abs(ws[0].R - 17.0) < 1e-6
    w = ws[0]
    assert w.n % 4 == 0 and abs(2 * math.pi * w.R / w.n - 3.0) <= 0.15 * 3.0      # the circle's count at the size
    width = (w.R - w.r) / w.rows
    assert 0.6 <= width / (2 * math.pi * w.r * (w.R / w.r) ** 0.5 / w.n) <= 1.6     # rows near square
    am = [x for x in SL._NOW["notes"] if x["field"] == "amended"]
    assert am and am[0]["value"]["count"] == w.n and "rings out to its face's edge" in am[0]["why"]
    SL.end()
    # a circle well beyond the ring: the drawn ring, as before
    far = _annulus_brep(tmp_path, ro=26.0)
    SL.begin({"holes": {"H1": {"rings": 2, "ring_mm": 5.72, "count": 22}}}, far, 1.0, {"aspect": 4.0})
    ws, _lines = _washers_on(far, 3.0)
    assert len(ws) == 1 and not ws[0].fill and ws[0].R < 17.0


def test_a_filled_annulus_meshes_with_no_triangles_at_its_circle(tmp_path, monkeypatch):
    """SHMESH-185 on a whole mesh: a plate with a tube standing round a 20 mm hole (the tube's foot a round feature line
    8 mm from the rim), rings wished round the hole - the rings go out to the tube's foot, every element round the hole
    a quad, every wish met (as amended)."""
    pytest.importorskip("OCP.BRepPrimAPI")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from meshpipeline.cad import midsurface as ms
    from meshpipeline.engines.gmsh import shell_adapter as SA
    from meshpipeline.engines.gmsh import shell_structured as ST

    monkeypatch.setattr(ST, "FILL_ANNULUS", True)
    T = 2.0
    shape = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 120.0, 100.0, T).Shape()
    tube = BRepAlgoAPI_Cut(BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(60, 50, T), gp_Dir(0, 0, 1)), 19.0, 12.0).Shape(),
                           BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(60, 50, T - 0.01), gp_Dir(0, 0, 1)), 17.0,
                                                    13.0).Shape()).Shape()
    shape = BRepAlgoAPI_Fuse(shape, tube).Shape()
    shape = BRepAlgoAPI_Cut(shape, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(60, 50, -1), gp_Dir(0, 0, 1)), 10.0,
                                                            T + 2).Shape()).Shape()
    rec, surf = ms.extract(shape, mm_per_unit=1.0)
    brep = tmp_path / "midsurface.brep"
    BRepTools.Write_s(surf, str(brep))
    req = {"sizes": {"global_mm": 3.0, "min_edge_mm": 1.5, "max_edge_mm": 4.5}}
    mesh, applied = SA.mesh_shell(brep, rec, mm_per_unit=1.0, requirements=req,
                                  plan={"holes": {"H1": {"rings": 2, "count": 22, "ring_mm": 5.72}}})
    xy = np.asarray(mesh.xyz, dtype=float)[:, :2]
    rad = np.linalg.norm(xy - np.array([60.0, 50.0]), axis=1)
    near = rad < 21.0
    assert not any(near[t].any() for t in np.asarray(mesh.trias, dtype=np.int64).reshape(-1, 3))
    assert applied["layout"]["met"] == 3
    lines = applied["quality"]["structure"]["hole_list"]
    assert any(h.get("filled_annulus") and h.get("washer") for h in lines)


def test_a_filled_annulus_meets_a_circle_in_uneven_pieces(tmp_path, monkeypatch):
    """SHMESH-187: the tube round the hole carries two ribs at uneven angles, so the annulus's circle is two arcs whose
    nodes the faces beyond share and are not evenly spaced - the circle held at the ring's count, its nodes stay put,
    the spokes turn to meet them (said: fill_twist), every element round the hole a quad."""
    pytest.importorskip("OCP.BRepPrimAPI")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf

    from meshpipeline.cad import midsurface as ms
    from meshpipeline.engines.gmsh import shell_adapter as SA
    from meshpipeline.engines.gmsh import shell_structured as ST

    monkeypatch.setattr(ST, "FILL_ANNULUS", True)
    T = 2.0
    shape = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 120.0, 100.0, T).Shape()
    tube = BRepAlgoAPI_Cut(BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(60, 50, T), gp_Dir(0, 0, 1)), 19.0, 12.0).Shape(),
                           BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(60, 50, T - 0.01), gp_Dir(0, 0, 1)), 17.0,
                                                    13.0).Shape()).Shape()
    shape = BRepAlgoAPI_Fuse(shape, tube).Shape()
    for deg in (10.0, 150.0):
        rib = BRepPrimAPI_MakeBox(gp_Pnt(60 + 18.5, 50 - 1.0, T), 14.0, 2.0, 8.0).Shape()
        turn = gp_Trsf()
        turn.SetRotation(gp_Ax1(gp_Pnt(60, 50, 0), gp_Dir(0, 0, 1)), math.radians(deg))
        shape = BRepAlgoAPI_Fuse(shape, BRepBuilderAPI_Transform(rib, turn, True).Shape()).Shape()
    shape = BRepAlgoAPI_Cut(shape, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(60, 50, -1), gp_Dir(0, 0, 1)), 10.0,
                                                            T + 2).Shape()).Shape()
    rec, surf = ms.extract(shape, mm_per_unit=1.0)
    brep = tmp_path / "midsurface.brep"
    BRepTools.Write_s(surf, str(brep))
    req = {"sizes": {"global_mm": 3.0, "min_edge_mm": 1.5, "max_edge_mm": 4.5}}
    mesh, applied = SA.mesh_shell(brep, rec, mm_per_unit=1.0, requirements=req,
                                  plan={"holes": {"H1": {"rings": 2, "count": 22, "ring_mm": 5.72}}})
    lines = applied["quality"]["structure"]["hole_list"]
    filled = [h for h in lines if h.get("filled_annulus")]
    assert filled and filled[0].get("washer") and filled[0].get("fill_twist") is not None, filled
    xy = np.asarray(mesh.xyz, dtype=float)[:, :2]
    z = np.asarray(mesh.xyz, dtype=float)[:, 2]
    near = (np.linalg.norm(xy - np.array([60.0, 50.0]), axis=1) < 17.5) & (z < T)
    assert not any(near[t].any() for t in np.asarray(mesh.trias, dtype=np.int64).reshape(-1, 3))


def _slot_brep(tmp_path, length=25.0, width=12.0, height=24.0):
    """A 80 x `height` plate with one slot (a rectangle with round ends) at its middle, as a .brep."""
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize(["-noenv"], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("slot")
        occ = gmsh.model.occ
        rect = occ.addRectangle(0, 0, 0, 80, height)
        slot = occ.addRectangle(40 - length / 2, height / 2 - width / 2, 0, length, width,
                                roundedRadius=width / 2 - 1e-3)
        occ.cut([(2, rect)], [(2, slot)])
        occ.synchronize()
        path = tmp_path / "slot.brep"
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    return path


def test_a_slot_takes_the_rings_the_plan_wishes(tmp_path, monkeypatch):
    """SHMESH-186: a hole of any shape (a slot's ring follows its rim) takes the layout plan's rings and width where the
    room holds them (a real 25 mm slot wished two rings had one row a size wide, its own for its room, and triangles
    at its round ends); with no wish, the mesher's own."""
    from meshpipeline.engines.gmsh import shell_structured as ST

    monkeypatch.setattr(ST, "LOOP_WISH", True)      # (off by default: see LOOP_WISH)
    brep = _slot_brep(tmp_path)
    ws, _lines = _washers_on(brep, 3.0)
    assert len(ws) == 1 and ws[0].loop is not None
    own = ws[0].rows
    SL.begin({"holes": {"H1": {"rings": 2, "ring_mm": 4.5, "count": 32}}}, brep, 1.0, {"aspect": 4.0})
    ws, _lines = _washers_on(brep, 3.0)
    assert len(ws) == 1 and ws[0].loop is not None and ws[0].rows == 2
    assert "as the layout plan asks" in ws[0].info.get("loop_wished", "")
    assert own == 1          # (6 mm to the plate's sides: one row a size wide of its own)


def test_a_big_holes_rings_end_at_the_faces_size(monkeypatch):
    """MIDMESH-14: a hole past the washer limit that the default plan rings takes the count its outer ring needs (on a
    real 20 mm hole at 3 mm, 22 round left the outer ring's elements 4.5 mm long and the face met them with a circle
    of triangles); its rim stays over RIM_LEAST of the size."""
    from meshpipeline.engines import midmesh_run as MR

    monkeypatch.setattr(MR, "OUTER_COUNT", True)      # (off by default: see OUTER_COUNT)

    draft = {"faces": [{"id": "F1", "default": {"size_mm": 3.0}}],
             "holes": [{"id": "H1", "face": "F1", "diameter_mm": 20.0, "to_edge_mm": 40.0,
                        "default": {"rings": 0, "why": "larger than the washer limit (6 element sizes across)"}}]}
    w = MR.default_plan(draft, "rings")["holes"]["H1"]
    n, d = w["count"], 20.0
    outer = 2 * math.pi * (10.0 + w["ring_mm"]) / n
    assert w["rings"] == 1 and n % 2 == 0 and n > 22         # (SHMESH-191: one ring, the washer)
    assert outer <= MR.OUTER_MATCH * 3.0 and math.pi * d / n >= MR.RIM_LEAST * 3.0
