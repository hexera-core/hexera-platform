# Responsibility: Verify the FEA measurement's local sizing facts: a long thin edge is cut into local thin spots linked into one band (PLAN-fea-37, PLAN-fea-41), copies of a part read alike wherever they are turned (PLAN-fea-37, own_diag), and a thin member running into a thick one is a refined junction whose thicker section and blend are resolved (PLAN-fea-38, PLAN-fea-40).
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


# ---------------------------------------------- PLAN-fea-40: the section a thin member runs into, and its blend ----
def test_the_block_a_plate_runs_into_is_held_six_through_two_depths_along():
    """A propeller's neck was 3-4 elements through its 30 mm (7-10 mm elements) beside 1.5 mm at the root line."""
    rec = _plate_on_block()
    joins = rec["junctions"]
    zs = [z for z in P.zones(rec) if z["kind"] == "section"]
    assert len(zs) == len(joins) and all(z["rule"] == P.SECTION_RULE for z in zs)
    for z, j in zip(zs, joins, strict=True):
        wall = P._face_wall(rec["faces"][j["faces"][1]])
        assert abs(z["size_m"] * 1e3 - wall / P.SECTION_ELEMENTS) < 1e-3 * wall
        assert abs(z["reach_m"] * 1e3 - P.SECTION_DEPTHS * float(j["thick_median_mm"])) < 1e-3 * z["reach_m"] * 1e3
        assert z["faces"] == [str(f) for f in j["faces"]]
    from meshpipeline.engines.fea_size_field import group_zones
    assert all(g["edge"] for g in group_zones(zs))


def _junction_record(radius_mm: float | None) -> dict:
    thick = {"thickness_min_mm": 30.0, "thickness_median_mm": 40.0}
    if radius_mm is not None:
        thick["radius_mm"] = radius_mm
    return {"faces": {"Face_1": {"thickness_min_mm": 4.0, "thickness_median_mm": 4.5}, "Face_2": thick},
            "junctions": [{"faces": ["Face_1", "Face_2"], "wall_mm": 4.0, "median_mm": 4.5, "thick_median_mm": 40.0}]}


def test_a_blend_gets_eight_per_quarter_turn_and_a_broad_curve_none():
    blend = [z for z in P.zones(_junction_record(12.0)) if z["kind"] == "blend"]
    assert len(blend) == 1 and blend[0]["faces"] == ["Face_2"]
    assert abs(blend[0]["size_m"] / (P.QUARTER * 12.0e-3 / P.BLEND_PER_QUARTER) - 1.0) < 1e-4
    assert P.BLEND_PER_QUARTER >= 8                      # the industry's 8-12 round a fillet at a change of section
    # a gently curved broad face (its bend larger than its own wall) is no blend: the section rule alone sizes it
    assert not [z for z in P.zones(_junction_record(100.0)) if z["kind"] == "blend"]
    assert [z for z in P.zones(_junction_record(100.0)) if z["kind"] == "section"]


# ---------------------------------------------- PLAN-fea-41: a thin edge is one band ----
def test_the_spots_of_a_thin_edge_are_linked_into_one_run_and_a_far_one_is_not():
    from meshpipeline.engines.fea_size_field import spot_links
    chain = [[10.0 * k, 0.0, 0.0, 4.0] for k in range(8)] + [[500.0, 0.0, 0.0, 4.0]]
    links = spot_links(chain)
    assert sorted(links) == [[k, k + 1] for k in range(7)]
    assert spot_links(chain[:1]) == []


def test_a_band_runs_from_one_spot_size_to_the_next_and_grows_at_the_plan_rate():
    from meshpipeline.engines.fea_size_field import _BallDistance
    g1 = P.GROWTH - 1.0
    balls = [[0.0, 0.0, 0.0, 0.004], [0.04, 0.0, 0.0, 0.004]]
    law = _BallDistance(balls, [0.0005, 0.0015], [[0, 1]], 0.0005, g1)

    def size(p):
        return 0.0005 + g1 * law(np.asarray([p], dtype=float))[0]

    assert abs(size([0.02, 0.0, 0.0]) - 0.001) < 1e-9                 # halfway: halfway between the two sizes
    assert abs(size([0.02, 0.014, 0.0]) - (0.001 + g1 * 0.01)) < 1e-9  # off the band: growing at the plan's rate
    unlinked = _BallDistance(balls, [0.0005, 0.0015], [], 0.0005, g1)
    assert 0.0005 + g1 * unlinked(np.asarray([[0.02, 0.0, 0.0]]))[0] > 0.004     # with no link: a gap of coarse mesh


def test_the_band_is_meshed_steady_between_two_spots():
    """The blade's trailing edge came as round patches of 0.5-2 mm with coarse mesh between them (133 balls)."""
    import gmsh

    from meshpipeline.engines.gmsh import fea_adapter as FA
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("band")
        gmsh.model.occ.addBox(0, 0, 0, 0.1, 0.03, 0.002)
        gmsh.model.occ.synchronize()
        top = next(t for _d, t in gmsh.model.getEntities(2)
                   if abs(gmsh.model.occ.getCenterOfMass(2, t)[2] - 0.002) < 1e-9)
        base = 0.006
        spots = [{"id": f"T{top}_{k}", "kind": "wall_spot", "faces": [f"Face_{top}"], "size_m": h, "reach_m": 0.002,
                  "thickness_m": 2 * h, "radius_m": 0.004, "at_m": [x, 0.015, 0.002]}
                 for k, (x, h) in enumerate(((0.02, 0.0006), (0.035, 0.0009), (0.05, 0.0006), (0.065, 0.0009),
                                             (0.08, 0.0006)), start=1)]
        gmsh.option.setNumber("Mesh.MeshSizeMax", base)
        for opt in ("Mesh.MeshSizeExtendFromBoundary", "Mesh.MeshSizeFromPoints", "Mesh.MeshSizeFromCurvature"):
            gmsh.option.setNumber(opt, 0)
        bg = FA.size_fields(gmsh, {"base_size_m": base, "growth": P.GROWTH, "zones": spots},
                            {t for _d, t in gmsh.model.getEntities(2)})
        gmsh.model.mesh.field.setAsBackgroundMesh(bg)
        gmsh.model.mesh.generate(2)
        _types, _tags, nodes = gmsh.model.mesh.getElements(2, top)
        tags, xyz, _p = gmsh.model.mesh.getNodes()
        at = {int(t): k for k, t in enumerate(tags)}
        x = np.asarray(xyz).reshape(-1, 3)
        tri = np.vectorize(at.get)(np.asarray(nodes[0]).reshape(-1, 3))
        c = x[tri].mean(axis=1)
        h = np.mean([np.linalg.norm(x[tri[:, a]] - x[tri[:, b]], axis=1) for a, b in ((0, 1), (1, 2), (2, 0))], axis=0)
        # along the line of spots, between them as at them: fine (a ball alone left 1.65 mm between two), the size
        # running from one spot's to the next
        for x0 in (0.02, 0.0275, 0.035, 0.0425, 0.05, 0.0575, 0.065, 0.0725, 0.08):
            near = (np.abs(c[:, 0] - x0) < 0.002) & (np.abs(c[:, 1] - 0.015) < 0.002)
            assert near.any() and float(np.median(h[near])) < 0.0012, (x0, float(np.median(h[near])))
        # and away from the band, the mesh grows to the base
        assert float(np.median(h[np.abs(c[:, 1] - 0.015) > 0.012])) > 0.002
    finally:
        gmsh.finalize()
