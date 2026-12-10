# Responsibility: Verify the FEA measurement's local sizing facts: a long thin edge is cut into local thin spots (PLAN-fea-37), copies of a part read alike wherever they are turned (PLAN-fea-37, own_diag), and a thin member running into a thick one is a junction the plan refines (PLAN-fea-38).
"""PLAN-fea-37 / PLAN-fea-38: thin spots are local, like parts read alike, junctions are refined."""
from __future__ import annotations

import math

import numpy as np

from meshpipeline.cad import fea_features as ff
from meshpipeline.engines import fea_plan as P


def _turn(p: np.ndarray, deg: float) -> np.ndarray:
    a = math.radians(deg)
    r = np.array([[math.cos(a), -math.sin(a), 0.0], [math.sin(a), math.cos(a), 0.0], [0.0, 0.0, 1.0]])
    return p @ r.T + np.array([300.0, -50.0, 7.0])


def _edge_readings(n: int = 80) -> tuple[np.ndarray, np.ndarray]:
    """Readings over a 700 mm blade face 120 mm wide whose trailing 15 mm is thin (1 mm at the edge, 4 mm in)."""
    rng = np.random.default_rng(3)
    x, y = rng.uniform(0, 700, n * 5), rng.uniform(0, 120, n * 5)
    t = np.where(y < 15, 1.0 + 0.2 * y, 10.0)
    return np.c_[x, y, np.zeros_like(x)], t


def test_a_long_thin_edge_is_cut_into_local_spots():
    """One ball round a whole trailing edge held its thinnest reading over most of the blade (a 357 mm ball)."""
    pts, t = _edge_readings()
    spacing = math.sqrt(700 * 120 / len(t))
    got = ff.thin_spots(pts, t, float(np.median(t)), spacing=spacing)
    assert got is not None and len(got["spots"]) > 10
    assert max(s["radius"] for s in got["spots"]) <= (ff.THIN_PIECE + ff.THIN_PAD) * spacing + 1e-9
    # each spot keeps its OWN thinnest reading: the size follows the thickness along and across the edge
    assert len({round(s["thickness"], 3) for s in got["spots"]}) > 3


def test_a_turned_copy_is_cut_the_same():
    pts, t = _edge_readings()
    spacing = math.sqrt(700 * 120 / len(t))
    a = ff.thin_spots(pts, t, float(np.median(t)), spacing=spacing)
    b = ff.thin_spots(_turn(pts, 120.0), t, float(np.median(t)), spacing=spacing)
    assert sorted(round(s["radius"], 6) for s in a["spots"]) == sorted(round(s["radius"], 6) for s in b["spots"])
    assert sorted(round(s["thickness"], 6) for s in a["spots"]) == sorted(round(s["thickness"], 6) for s in b["spots"])


def test_a_part_turned_has_the_same_own_size():
    from meshpipeline.engines.fea_driver import own_diag
    rng = np.random.default_rng(1)
    p = rng.uniform([0, 0, 0], [700, 120, 15], (2000, 3))
    assert abs(own_diag(p) - own_diag(_turn(p, 120.0))) < 1e-6 * own_diag(p)


def _plate_on_block():
    """A 4 mm plate running into a 30 mm block (a web into a boss), as the CAD measures it."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    from meshpipeline.cad.fea_measure import measure_cad_surface
    block = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(30, 40, 30)).Shape()
    plate = BRepPrimAPI_MakeBox(gp_Pnt(30, 0, 13), gp_Pnt(150, 40, 17)).Shape()
    fuse = BRepAlgoAPI_Fuse(block, plate)
    fuse.Build()
    return measure_cad_surface(fuse.Shape(), mm_per_unit=1.0)[0]


def test_a_thin_member_into_a_thick_one_is_a_refined_junction():
    rec = _plate_on_block()
    joins = rec.get("junctions") or []
    assert joins, "the plate's faces meeting the block are junctions"
    assert all(float(j["thick_median_mm"]) >= ff.JUNCTION_RATIO * float(j["median_mm"]) for j in joins)
    zs = [z for z in P.zones(rec) if z["kind"] == "junction"]
    assert zs and all(z["rule"] == "PLAN-fea-38" for z in zs)
    # 3 through the 4 mm plate where it meets the block, held one plate-wall deep
    assert min(z["size_m"] for z in zs) * 1e3 <= 4.0 / P.STRESS_WALL_ELEMENTS * 1.05
    from meshpipeline.engines.fea_size_field import group_zones
    assert all(g["edge"] for g in group_zones(zs))


def test_one_box_has_no_junction():
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    from meshpipeline.cad.fea_measure import measure_cad_surface
    rec = measure_cad_surface(BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(100, 40, 4)).Shape(), mm_per_unit=1.0)[0]
    assert not rec.get("junctions")
