# Responsibility: Verify SURF-20 (cad/two_skins, engines/surface_run): a surface file that is BOTH SIDES of a sheet -
# loose faces, no solid, the two skins a thickness apart with the thin edge faces between them - is found, its
# thickness measured, and it is meshed at its mid-surface (sewn into a solid and sent down the solid route's
# extraction, SURF-20a; else the mid-faces of its pairs, SURF-20b), never as two skins; a true single surface and a
# closed skin go on exactly as before; the stage says what was found.
# Boundaries: small shapes drawn here (a bent bracket 2 mm thick with a hole, written as loose faces a hair apart),
# the real surface run and shell mesher; no solver run, no store.
from __future__ import annotations

import math
from pathlib import Path

import pytest

pytest.importorskip("OCP.BRepPrimAPI")
pytest.importorskip("gmsh")

from tests import surface_fixtures as sx  # noqa: E402

from meshpipeline.cad import midsurface as ms  # noqa: E402
from meshpipeline.cad import two_skins as ts  # noqa: E402
from meshpipeline.engines import surface_run  # noqa: E402

T = 2.0          # the sheet's thickness, mm
R = 4.0          # the bend's mid radius
A, B, W = 60.0, 40.0, 50.0


def _arc(p1, pm, p2):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
    from OCP.GC import GC_MakeArcOfCircle

    return BRepBuilderAPI_MakeEdge(GC_MakeArcOfCircle(sx._pnt(p1), sx._pnt(pm), sx._pnt(p2)).Value()).Edge()


def _line(p, q):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge

    return BRepBuilderAPI_MakeEdge(sx._pnt(p), sx._pnt(q)).Edge()


def bent_sheet():
    """The solid of sx.bracket's mid-surface, T thick: two flanges, the bend between them, a hole in the long one."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.gp import gp_Vec

    h, c = T / 2.0, math.sqrt(0.5)
    ro, ri = R + h, R - h
    mk = BRepBuilderAPI_MakeWire()
    for e in (_line((A, 0, -h), (R, 0, -h)),
              _arc((R, 0, -h), (R - ro * c, 0, R - ro * c), (-h, 0, R)),
              _line((-h, 0, R), (-h, 0, B)), _line((-h, 0, B), (h, 0, B)), _line((h, 0, B), (h, 0, R)),
              _arc((h, 0, R), (R - ri * c, 0, R - ri * c), (R, 0, h)),
              _line((R, 0, h), (A, 0, h)), _line((A, 0, h), (A, 0, -h))):
        mk.Add(e)
    solid = BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(mk.Wire()).Face(), gp_Vec(0, W, 0)).Shape()
    return sx._cut(solid, sx._cyl((A * 0.6, W / 2, -5), (0, 0, 1), 5.0, 10))


def loose_skins(gap: float = 0.03):
    """The bent sheet's faces written loose, each flat face moved `gap` along its own plane (neighbours no longer
    meet), as an IGES of trimmed surfaces would bring them."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane

    out = []
    for k, f in enumerate(sx.faces_of(bent_sheet())):
        s = BRepAdaptor_Surface(f)
        if s.GetType() == GeomAbs_Plane:
            n = s.Plane().Axis().Direction()
            v = (n.Y(), -n.X(), 0.0) if abs(n.Z()) < 0.9 else (1.0, 0.0, 0.0)
            ln = math.sqrt(sum(x * x for x in v)) or 1.0
            f = sx.moved(f, [(-1) ** k * gap * x / ln for x in v])
        out.append(f)
    return sx.compound(out)


def _mid_area() -> float:
    return W * ((A - R) + (B - R) + 0.5 * math.pi * R) - math.pi * 25.0


def test_found_and_measured():
    got = ts.detect(ms._faces(loose_skins()), mm_per_unit=1.0)
    assert got.two_skins, got.why
    assert got.thickness_mm == pytest.approx(T, rel=0.02)
    assert got.paired_share > 0.95 and not got.left
    assert got.edges, "the thin faces between the skins are the sheet's edges"


def test_single_surfaces_are_not_two_skins():
    for shape in (sx.bracket(), sx.plate_with_hole(), sx.tray(), sx.strip_of_plates()):
        got = ts.detect(ms._faces(shape), mm_per_unit=1.0)
        assert not got.two_skins, got.why
        assert ts.read(shape, mm_per_unit=1.0) is None


def test_a_thick_closed_skin_is_no_thin_sheet():
    assert not ts.detect(ms._faces(sx.closed_skin()), mm_per_unit=1.0).two_skins


def test_sewn_into_a_solid_of_the_sheet():
    skins = loose_skins()
    got = ts.detect(ms._faces(skins), mm_per_unit=1.0)
    solid = ts.sew_solid(ms._faces(skins), got, mm_per_unit=1.0)
    assert solid is not None
    assert solid.volume_mm3 == pytest.approx(ms._volume(bent_sheet()), rel=0.02)
    assert solid.tol_mm <= 0.25 * T


def test_mid_faces_of_the_pairs():
    skins = loose_skins()
    got = ts.read(skins, mm_per_unit=1.0)
    assert got is not None and got.mids and not got.no_mid
    area = sum(ms._area(f) for f in got.mids)
    assert area == pytest.approx(_mid_area(), rel=0.03)
    assert all(t == pytest.approx(T, rel=0.02) for t in got.mid_t_mm)


def sloped_plate(slope_deg: float = 35.0, r: float = 5.0):
    """A flat plate T thick, sloped `slope_deg` about x, a round hole r punched straight down through it (z), written
    as its loose faces: both skins' holes are ellipses a wall's slope apart."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Trsf

    box = BRepPrimAPI_MakeBox(gp_Pnt(-40, -40, -T / 2), 80, 80, T).Shape()
    turn = gp_Trsf()
    turn.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0)), math.radians(slope_deg))
    plate = BRepBuilderAPI_Transform(box, turn, True).Shape()
    return sx.compound(sx.faces_of(sx._cut(plate, sx._cyl((0, 0, -30), (0, 0, 1), r, 60))))


def _nearest_to_axis(mids) -> float:
    import numpy as np

    pts = np.vstack([ts._nodes(f, 0.05, 0.5) for f in mids])
    return float(np.hypot(pts[:, 0], pts[:, 1]).min())


def test_a_hole_on_a_slope_is_cut_on_its_bore(monkeypatch):
    # the pair's half-offsets lap with both skins' holes cut: the hole as two ellipses laid over each other, horns of
    # metal where they cross. Drawn again on its bore: round about the bore's axis, the bore's own width
    monkeypatch.setattr(ts, "ROUND_HOLES", False)
    before = ts.read(sloped_plate(), mm_per_unit=1.0)
    monkeypatch.setattr(ts, "ROUND_HOLES", True)
    got = ts.read(sloped_plate(), mm_per_unit=1.0)
    assert got is not None and got.holes_rounded == 1 and got.summary()["holes_rounded"] == 1
    assert _nearest_to_axis(got.mids) == pytest.approx(5.0, abs=0.02)
    # metal given back where the two holes did not lap, never taken
    assert sum(ms._area(f) for f in got.mids) > sum(ms._area(f) for f in before.mids)
    # a hole square to its sheet is left as the pairs cut it
    assert ts.read(sloped_plate(0.0), mm_per_unit=1.0).holes_rounded == 0


def test_the_mid_faces_are_never_fused_as_a_whole(tmp_path, monkeypatch):
    from meshpipeline.cad import surface_model as sm

    calls: list[int] = []
    real = sm.imprint
    monkeypatch.setattr(sm, "imprint", lambda sewn: calls.append(1) or real(sewn))
    rec = _run(tmp_path, loose_skins())
    assert rec["made"] and rec["surface"]["two_skins"]["route"] == surface_run.ROUTE_MIDS
    assert not calls


def _run(tmp_path: Path, shape, **kw) -> dict:
    src = Path(sx.write_iges(shape, tmp_path / "skins.igs"))
    ws = tmp_path / "ws"
    ws.mkdir()
    return surface_run.run(ws, src, mm_per_unit=1.0, said_shell=True, source=src.name, **kw)


def test_run_meshes_the_mid_faces_of_the_pairs(tmp_path):
    rec = _run(tmp_path, loose_skins())
    two = rec["surface"]["two_skins"]
    assert rec["made"] and surface_run.is_surface(rec)
    assert two["route"] == surface_run.ROUTE_MIDS
    assert rec["walls_mm"] == [pytest.approx(T, rel=0.02)]
    assert rec["surface"]["thickness_set"] is True
    assert rec["words"].startswith(f"This file is both sides of a {T:g} mm sheet, so its mid-surface is meshed as a shell")
    deck = (tmp_path / "ws" / "shell.bdf").read_text()
    assert "measured between the file's two sides" in deck
    # the shell lies at the middle: the mesh spans the mid-surface's box, not the skins'
    lo, hi = rec["bounds_m"][:3], rec["bounds_m"][3:]
    assert (hi[0] - lo[0]) * 1000 == pytest.approx(A, abs=0.3)
    assert lo[2] * 1000 == pytest.approx(0.0, abs=0.3)
    # covered against the mid-surface (half the skins), not the skins themselves
    assert rec["coverage"]["of"] == "mid-surface" and rec["coverage"]["share"] > 0.9
    # the sheet's hole stays a hole: no more shell than the paired faces' half
    assert rec["coverage"]["share"] < 1.03


def test_the_mesher_finds_the_surface_split_already(tmp_path, monkeypatch):
    # SPLIT_ONCE: the mesher's own split (closed faces cut, offset faces re-made) done once before it; every whole mesh
    # it makes then finds nothing to change, and the record names each face of the surface it reads
    import json

    from OCP.BRep import BRep_Builder
    from OCP.BRepTools import BRepTools
    from OCP.TopoDS import TopoDS_Shape

    from meshpipeline.engines.gmsh import shell_adapter as sa

    changing: list[int] = []          # for each split, how many faces it changed
    real = sa._rebuild

    def watch(brep, owners, out, change):
        n = [0]

        def seen(k, f):
            got = change(k, f)
            n[0] += got is not None
            return got
        try:
            return real(brep, owners, out, seen)
        finally:
            changing.append(n[0])

    monkeypatch.setattr(sa, "_rebuild", watch)
    rec = _run(tmp_path, loose_skins())
    assert rec["made"] and rec["surface"]["two_skins"]["route"] == surface_run.ROUTE_MIDS
    shell = tmp_path / "ws" / "_shell"
    surface = TopoDS_Shape()
    BRepTools.Read_s(surface, str(shell / ms.SURFACE_FILE), BRep_Builder())
    assert len(ms._faces(surface)) == len(json.loads((shell / ms.RECORD_FILE).read_text())["surface_faces"])
    # one split changes faces (made once, before the mesher); the mesher's own find nothing left to change
    assert changing and not any(changing[1:]), changing


def test_run_sews_a_solid_when_no_mid_face_is_made(tmp_path, monkeypatch):
    monkeypatch.setattr(surface_run, "_two_skins_mids", lambda *a, **k: None)
    rec = _run(tmp_path, loose_skins())
    two = rec["surface"]["two_skins"]
    assert rec["made"] and two["route"] == surface_run.ROUTE_SOLID
    assert rec["walls_mm"] == [pytest.approx(T, rel=0.02)]
    assert "both sides of a" in rec["words"]
    assert "PSHELL" in (tmp_path / "ws" / "shell.bdf").read_text()


def test_the_users_thickness_stands(tmp_path):
    rec = _run(tmp_path, loose_skins(), thickness_mm=3.0)
    assert rec["made"] and rec["walls_mm"] == [3.0]
    assert rec["surface"]["two_skins"]["route"] == surface_run.ROUTE_MIDS
    assert "at the 3 mm you gave" in rec["words"]


def test_a_single_surface_is_as_before(tmp_path):
    rec = _run(tmp_path, sx.bracket(), thickness_mm=2.0)
    assert rec["made"] and "two_skins" not in rec["surface"]
    assert rec["words"].startswith(surface_run.SURFACE_LINE) or surface_run.SURFACE_LINE in rec["words"]


def test_stage_says_both_sides():
    from meshpipeline.application import surface_check as sc

    reading = {"kind": "gap", "why": "", "faces": 12, "sheets": 1, "two_skins": {
        "thickness_mm": 3.0, "thickness_lo_mm": 2.97, "thickness_hi_mm": 3.04, "pairs": 5, "paired_share": 1.0,
        "left_area_mm2": 0.0}}
    from meshpipeline.cad.fea_measure import FACT_KEY

    facts = {FACT_KEY: {"surface_model": reading}}
    view = sc.view(facts, [{"role": "user", "content": "mesh it as a shell"}], live=False)
    assert view is not None
    assert view["label"] == ("This file is both sides of a 3 mm sheet, so its mid-surface is meshed as a shell, "
                             "3 mm thick.")
    assert view["reason"] == ""
