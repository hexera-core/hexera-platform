# Responsibility: A part whose thin faces all meet at a sharp edge (a blade) still shows its thinnest wall: the taper
# rule leaves those faces unread for sizing, and the part's thinnest wall reads them by their median wall (live run 2,
# 15 Dec: a propeller's panel said the hub's 3.17 mm beside blade tips 0.12-0.27 mm thick).
# Boundaries: a synthetic wedge-edged blade on a block (OCC), cad/fea_measure and application/fea_check.measure_view.
from __future__ import annotations

import pytest

pytest.importorskip("OCP")


def _blade_on_a_hub():
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakePrism
    from OCP.gp import gp_Pnt, gp_Vec
    # a lens-like section 20 mm long, 0.4 mm thick in the middle, sharp at both ends, swept 60 mm along y
    poly = BRepBuilderAPI_MakePolygon()
    for x, z in ((0, 0), (10, 0.2), (20, 0), (10, -0.2)):
        poly.Add(gp_Pnt(x, 0, z))
    poly.Close()
    blade = BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(poly.Wire()).Face(), gp_Vec(0, 60, 0)).Shape()
    hub = BRepPrimAPI_MakeBox(gp_Pnt(-5, -10, -5), 30, 10, 10).Shape()
    return BRepAlgoAPI_Fuse(blade, hub).Shape()


def test_a_blade_shows_its_own_thin_wall_not_the_hubs():
    from meshpipeline.application.fea_check import measure_view
    from meshpipeline.cad.fea_measure import FACT_KEY, measure_cad
    rec = measure_cad(_blade_on_a_hub(), mm_per_unit=1.0)
    tap = rec["thickness"].get("tapered")
    assert tap and tap["min_mm"] < 0.5, rec["thickness"]
    view = measure_view({FACT_KEY: {**rec, "measured": True}})
    assert view["thickness_min_mm"] == tap["min_mm"] and view["thickness_face"] == tap["face"]
