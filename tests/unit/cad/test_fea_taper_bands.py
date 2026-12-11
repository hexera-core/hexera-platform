# Responsibility: Pin PLAN-fea-42 and PLAN-fea-43 (10 Dec): a wall that thins towards an edge is sized in bands along that edge, and one that thins with no edge along it in bands round its thinnest part, never a row of balls - the measure's runs and bands, the plan's zones, the size field's law along the edge (and inside a stretch of it), and the check that reads each band on the mesh.
# Boundaries: readings, records and meshes written by hand, one wedge plate built with OpenCASCADE and measured in-process; nothing is meshed.
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from meshpipeline.cad import fea_features as ff
from meshpipeline.engines import fea_checks as C
from meshpipeline.engines import fea_plan as P
from meshpipeline.engines import fea_size_field as SF

SPACING = 1.0


def _edge_along_x(length: float = 100.0, pieces: int = 50, other: int = 7):
    """A straight edge on the x axis in `pieces` segments, shared with face `other`."""
    x = np.linspace(0.0, length, pieces + 1)
    a = np.c_[x[:-1], np.zeros(pieces), np.zeros(pieces)]
    b = np.c_[x[1:], np.zeros(pieces), np.zeros(pieces)]
    return a, b, np.full(pieces, other, dtype=np.int64)


def _strip(x0: float, x1: float, depth: float, n: int = 240, seed: int = 3):
    """Thin readings in a strip beside the x axis: the wall grows with the distance y from the edge."""
    rng = np.random.default_rng(seed)
    p = np.c_[x0 + rng.random(n) * (x1 - x0), 0.2 + rng.random(n) * (depth - 0.2), np.zeros(n)]
    return p, 0.5 + 0.2 * p[:, 1]


def test_the_bands_grow_away_from_the_edge_and_no_reading_is_thinner_than_its_band():
    p, t = _strip(0.0, 100.0, 4.0)
    bands = ff.taper_bands(p[:, 1], t, SPACING)
    walls = [b["thickness"] for b in bands]
    reaches = [b["reach"] for b in bands]
    assert 2 <= len(bands) <= ff.TAPER_MAX_BANDS
    assert walls == sorted(walls) and reaches == sorted(reaches)
    assert walls[0] == pytest.approx(t.min())
    # every reading lies in a band, and reads no thinner than the band it lies in
    assert reaches[-1] == pytest.approx(p[:, 1].max() + ff.THIN_PAD * SPACING)
    inner = 0.0
    for b in bands:
        here = (p[:, 1] >= inner) & (p[:, 1] < b["reach"])
        assert not here.any() or t[here].min() >= b["thickness"] - 1e-12
        inner = b["reach"]
    for near, far in zip(walls[:-1], walls[1:], strict=True):
        assert far >= ff.TAPER_BAND_RATIO * near


def test_thin_readings_along_an_edge_are_one_run_and_none_is_left_for_a_spot():
    p, t = _strip(0.0, 100.0, 4.0)
    runs, used = ff.taper_runs(p, t, _edge_along_x(), SPACING)
    assert len(runs) == 1 and used.all()
    run = runs[0]
    assert run["other"] == 7 and run["readings"] == len(p) and "within" not in run
    assert run["length"] > 90.0


def test_a_run_over_a_stretch_of_the_edge_is_held_to_that_stretch():
    p, t = _strip(40.0, 60.0, 3.0, n=80)
    runs, used = ff.taper_runs(p, t, _edge_along_x(), SPACING)
    assert len(runs) == 1 and used.all()
    mid, radius = runs[0]["within"]
    assert mid == pytest.approx([50.0, 0.0, 0.0], abs=1.0)
    assert 10.0 <= radius <= 10.0 + 2 * SPACING


def test_a_thin_spot_beside_an_edge_is_no_run():
    # as wide as it is long, and one well away from every edge: thin spots, as before
    p, t = _strip(48.0, 52.0, 4.0, n=40)
    assert ff.taper_runs(p, t, _edge_along_x(), SPACING)[0] == []
    q = p + np.array([0.0, 20.0, 0.0])
    runs, used = ff.taper_runs(q, t, _edge_along_x(), SPACING)
    assert runs == [] and not used.any()


def test_the_runs_ends_at_the_faces_corners_belong_to_the_run():
    # the face's next edge runs up from the run's end: the readings in the corner are nearer it, and still the run's
    a, b, other = _edge_along_x()
    up = np.linspace(0.0, 30.0, 16)
    a = np.vstack([a, np.c_[np.zeros(15), up[:-1], np.zeros(15)]])
    b = np.vstack([b, np.c_[np.zeros(15), up[1:], np.zeros(15)]])
    other = np.r_[other, np.full(15, 9, dtype=np.int64)]
    p, t = _strip(0.0, 100.0, 4.0, n=400)
    corner = p[:, 0] < p[:, 1]                       # nearer the other edge
    assert 0 < corner.sum() < ff.TAPER_MIN_READINGS * 3
    runs, used = ff.taper_runs(p, t, (a, b, other), SPACING)
    assert [r["other"] for r in runs] == [7] and used.all()


def test_thin_spots_gives_the_runs_as_tapers_and_only_the_rest_as_spots():
    p, t = _strip(0.0, 100.0, 4.0)
    lone = np.array([[50.0, 30.0, 0.0], [50.3, 30.2, 0.0]])          # a thin spot in the middle of the face
    rng = np.random.default_rng(5)
    rest = np.c_[rng.random(600) * 100.0, 6.0 + rng.random(600) * 40.0, np.zeros(600)]
    points = np.vstack([p, lone, rest])
    readings = np.r_[t, [0.4, 0.45], np.full(600, 3.0)]
    found = ff.thin_spots(points, readings, float(np.median(readings)), spacing=SPACING, edges=_edge_along_x())
    assert found["wall"] == pytest.approx(3.0) and found["dropped"] is None
    assert len(found["tapers"]) == 1 and found["tapers"][0]["readings"] == len(p)
    assert len(found["spots"]) == 1 and found["spots"][0]["thickness"] == pytest.approx(0.4)
    # with no edges told (an old caller) every thin reading is a spot, as before
    assert ff.thin_spots(points, readings, float(np.median(readings)), spacing=SPACING)["tapers"] == []


RECORD = {
    "bodies": 1,
    "thickness": {"min_mm": 0.6, "face": "Face_4"},
    "faces": {
        "Face_4": {"kind": "plane", "thickness_min_mm": 0.6, "thickness_wall_mm": 1.2,
                   "tapers": [{"edge": ["Face_4", "Face_10"], "length_mm": 120.0, "readings": 286,
                               "bands": [{"reach_mm": 0.9, "thickness_mm": 0.6}, {"reach_mm": 2.1, "thickness_mm": 0.8},
                                         {"reach_mm": 4.3, "thickness_mm": 1.0}, {"reach_mm": 5.0, "thickness_mm": 1.3}]},
                              {"edge": ["Face_4", "Face_6"], "length_mm": 40.0, "readings": 30,
                               "within_mm": [10.0, 0.0, 0.0, 21.0],
                               "bands": [{"reach_mm": 1.5, "thickness_mm": 0.8}]}]},
        "Face_6": {"kind": "plane", "thickness_min_mm": 1.2},
        "Face_10": {"kind": "plane", "thickness_min_mm": 60.0},
    },
    "hot_spots": [],
}


def test_the_plan_sizes_each_band_two_through_its_wall_out_to_its_reach():
    zs = [z for z in P.zones(RECORD) if z["kind"] == "taper"]
    assert [z["id"] for z in zs] == ["B4_1_1", "B4_1_2", "B4_1_3", "B4_2_1"]     # (the 1.3 mm band: the face's own wall does it)
    for z, (wall, reach) in zip(zs, [(0.6, 0.9), (0.8, 2.1), (1.0, 4.3), (0.8, 1.5)], strict=True):
        assert z["rule"] == "PLAN-fea-42"
        assert z["size_m"] == pytest.approx(wall / P.WALL_ELEMENTS * 1e-3) and z["reach_m"] == pytest.approx(reach * 1e-3)
        assert z["thickness_m"] == pytest.approx(wall * 1e-3)
    assert zs[0]["faces"] == ["Face_4", "Face_10"] and "within_m" not in zs[0]
    assert zs[3]["within_m"] == pytest.approx([10e-3, 0.0, 0.0, 21e-3])
    assert next(z for z in P.zones(RECORD) if z["id"] == "W4")["thickness_m"] == pytest.approx(1.2e-3)


def test_a_thin_spot_the_caps_left_out_holds_the_faces_own_wall():
    rec = {"bodies": 1, "thickness": {"min_mm": 0.7, "face": "Face_4"}, "hot_spots": [],
           "faces": {"Face_4": {"kind": "plane", "thickness_min_mm": 0.5, "thickness_wall_mm": 1.2,
                                "thin_dropped_mm": 0.7}}}
    wall = next(z for z in P.zones(rec) if z["id"] == "W4")
    assert wall["size_m"] == pytest.approx(0.35e-3) and "thinnest of the rest" in wall["why"]


def _cube(side: float = 20.0):
    """One cube (mm), outward facing, faces Part_1_Face_j: Face_1 is x = 0, Face_3 is y = 0 (they share the z edge)."""
    quads = ((0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5))
    xyz = [(side * i, side * j, side * m) for i in (0, 1) for j in (0, 1) for m in (0, 1)]
    tris, label, names = [], [], []
    for j, (q0, q1, q2, q3) in enumerate(quads, start=1):
        names.append(f"Part_1_Face_{j}")
        tris += [(q0, q2, q1), (q0, q3, q2)]
        label += [j - 1] * 2
    return SimpleNamespace(xyz=np.asarray(xyz, float), tris=np.asarray(tris), label=np.asarray(label), names=names)


def _band(size: float, reach: float, **more) -> dict:
    return {"id": "B1_1_1", "kind": "taper", "faces": ["Part_1_Face_1", "Part_1_Face_3"], "size_m": size,
            "reach_m": reach, "rule": "PLAN-fea-42", **more}


def test_the_size_is_held_along_the_edge_out_to_the_reach_and_grows_past_it():
    field = SF.SizeField(_cube(), [_band(0.3e-3, 1e-3)], growth=1.25)
    z = np.array([2e-3, 10e-3, 18e-3])
    for off, want in ((0.0, 0.3e-3), (0.9e-3, 0.3e-3), (3e-3, 0.3e-3 + 0.25 * 2e-3)):
        p = np.c_[np.full(3, off), np.zeros(3), z]            # on face y = 0, `off` from the shared edge, all along it
        assert field.sizes(p)[0] == pytest.approx(want, rel=1e-3)


def test_a_stretch_of_the_edge_holds_its_bands_inside_its_own_ball_only():
    zone = _band(0.3e-3, 1e-3, within_m=[0.0, 0.0, 5e-3, 4e-3])
    groups = SF.group_zones([zone, _band(0.3e-3, 1e-3) | {"id": "B1_2_1"}])
    assert sorted(bool(g.get("within")) for g in groups) == [False, True]          # never joined with a whole edge
    field = SF.SizeField(_cube(), [zone], growth=1.25)
    on_edge = np.array([[0.0, 0.0, 5e-3], [0.0, 0.0, 8.5e-3], [0.0, 0.0, 15e-3]])
    inside, at_rim, outside = field.sizes(on_edge)[0]
    assert inside == pytest.approx(0.3e-3) and at_rim == pytest.approx(0.3e-3)
    assert outside == pytest.approx(0.3e-3 + 0.25 * 6e-3, rel=1e-3)                # 6 mm past the ball, on the edge
    tiled, each = field.sizes(on_edge), field._sizes_each(on_edge, 0.0)
    assert np.array_equal(tiled[0], each[0])


def _two_faces():
    """Face 1 in z = 0: rows of 0.25 mm triangles for y in 0-1 mm and of 0.5 mm for y in 1-3 mm, x 0-10 mm. Face 2
    hangs from the y = 0 edge. Metres."""
    xyz, f1, f2 = [], [], []

    def node(x, y, z=0.0):
        xyz.append((x * 1e-3, y * 1e-3, z * 1e-3))
        return len(xyz)                                        # node ids from 1

    for y0, y1, h in ((0.0, 1.0, 0.25), (1.0, 3.0, 0.5)):
        for j in range(int(round((y1 - y0) / h))):
            for i in range(int(round(10.0 / h))):
                a, b = node(i * h, y0 + j * h), node((i + 1) * h, y0 + j * h)
                c, d = node((i + 1) * h, y0 + (j + 1) * h), node(i * h, y0 + (j + 1) * h)
                f1 += [(a, b, c), (a, c, d)]
    # the edge's own nodes are face 1's first row; face 2 uses them
    row = [k + 1 for k, p in enumerate(xyz) if p[1] == 0.0]
    low = node(5.0, 0.0, -1.0)
    f2 = [(row[k], row[k + 1], low) for k in range(len(row) - 1)]
    return SimpleNamespace(node_ids=np.arange(1, len(xyz) + 1), xyz=np.asarray(xyz, float),
                           faces={1: np.asarray(f1), 2: np.asarray(f2)}, elements=[])


def test_the_check_reads_each_band_between_the_one_before_it_and_its_own_reach():
    mesh = _two_faces()
    assert C.band_size(mesh, [1], [2], 0.0, 1e-3) == pytest.approx(0.25e-3)
    assert C.band_size(mesh, [1], [2], 1e-3, 3e-3) == pytest.approx(0.5e-3)
    assert C.band_size(mesh, [1], [2], 5e-3, 9e-3) is None                      # no triangle that far from the edge
    assert C.band_size(mesh, [1], [3], 0.0, 1e-3) is None                       # the faces share no edge
    # a stretch: only the edge's nodes inside the ball count, so the far end of the face is in no band of it
    near = C.band_size(mesh, [1], [2], 0.0, 1e-3, [1e-3, 0.0, 0.0, 1e-3])
    assert near == pytest.approx(0.25e-3)
    plan = {"base_size_m": 1e-3, "zones": [
        {"id": "B1_1_1", "kind": "taper", "faces": ["Face_1", "Face_2"], "size_m": 0.25e-3, "reach_m": 1e-3,
         "thickness_m": 0.5e-3, "rule": "PLAN-fea-42"},
        {"id": "B1_1_2", "kind": "taper", "faces": ["Face_1", "Face_2"], "size_m": 0.3e-3, "reach_m": 3e-3,
         "thickness_m": 0.6e-3, "rule": "PLAN-fea-42"}]}
    got = C.measure(mesh, plan)
    rows = {r["zone"]: r for r in got["through_wall"]["rows"]} if isinstance(got.get("through_wall"), dict) and \
        "rows" in got["through_wall"] else None
    assert got["short"] == ["B1_1_2"]                                            # 0.6 mm wall at 0.5 mm: 1.2 through
    if rows is not None:
        assert rows["B1_1_1"]["band"] and rows["B1_1_1"]["elements"] == pytest.approx(2.0)


def test_a_wedge_plates_thin_end_is_sized_in_bands_along_its_end_edge():
    pytest.importorskip("OCP.BRepPrimAPI")
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.gp import gp_Pnt, gp_Vec

    from meshpipeline.cad.fea_measure import measure_cad

    # 40 mm long, 60 mm wide, 0.6 mm thick at one end and 3 mm at the other
    poly = BRepBuilderAPI_MakePolygon()
    for x, y in ((0, 0), (40, 0), (40, 3.0), (0, 0.6)):
        poly.Add(gp_Pnt(x, y, 0.0))
    poly.Close()
    wedge = BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(poly.Wire()).Face(), gp_Vec(0, 0, 60)).Shape()
    rec = measure_cad(wedge, mm_per_unit=1.0)
    with_runs = {n: r for n, r in rec["faces"].items() if r.get("tapers")}
    assert len(with_runs) == 2                                  # the two broad faces, each along the thin end's edge
    for row in with_runs.values():
        assert len(row["tapers"]) == 1 and not row.get("thin_spots")
        run = row["tapers"][0]
        assert run["length_mm"] > 50.0 and "within_mm" not in run
        walls = [b["thickness_mm"] for b in run["bands"]]
        assert walls == sorted(walls) and 0.6 <= walls[0] < 0.75
    zs = [z for z in P.zones(rec) if z["kind"] == "taper"]
    assert zs and min(z["size_m"] for z in zs) == pytest.approx(0.3e-3, rel=0.2)
    assert not any(z["kind"] == "wall_spot" for z in P.zones(rec))


# ---- PLAN-fea-43: a thin run with no edge along it ----

def _ridge(length: float = 60.0, half: float = 6.0):
    """Thin readings on a grid round the line y = 30: 0.4 mm on it, 0.1 mm thicker per mm away from it."""
    x, o = np.meshgrid(np.arange(0.0, length + 1e-9, SPACING), np.arange(-half, half + 1e-9, SPACING))
    p = np.c_[x.ravel(), 30.0 + o.ravel(), np.zeros(x.size)]
    return p, 0.4 + 0.1 * np.abs(o.ravel())


def test_a_thin_run_with_no_edge_is_sized_in_bands_round_its_thinnest_part():
    p, t = _ridge()
    run = ff.thin_run(p, t, SPACING)
    bands = run["bands"]
    walls = [b["thickness"] for b in bands]
    assert run["readings"] == len(p) and len(bands) >= 3
    assert walls[0] == pytest.approx(0.4) and walls == sorted(walls)
    assert [b["reach"] for b in bands] == sorted(b["reach"] for b in bands)
    assert sum(len(b["at"]) for b in bands) <= ff.MAX_RUN_BALLS
    # every band's balls stand on the thinnest part (the line, within one band of its wall) ...
    for b in bands:
        assert np.abs(b["at"][:, 1] - 30.0).max() <= 1.0 + 1e-9
    # ... and every reading is inside a ball of a band no thicker than its own wall
    for q, wall in zip(p, t, strict=True):
        held = [b["thickness"] for b in bands if np.linalg.norm(b["at"] - q, axis=1).min() <= b["radius"] + 1e-9]
        assert held and min(held) <= wall + 1e-9
    # the same balls however the readings come, and a handful of readings is a spot, not a run
    again = ff.thin_run(p[::-1], t[::-1], SPACING)
    assert all(np.array_equal(a["at"], b["at"]) for a, b in zip(bands, again["bands"], strict=True))
    assert ff.thin_run(p[:5], t[:5], SPACING) is None


def test_a_long_run_spaces_its_balls_wider_and_still_holds_every_reading():
    p, t = _ridge(length=600.0, half=3.0)
    run = ff.thin_run(p, t, SPACING)
    assert sum(len(b["at"]) for b in run["bands"]) <= ff.MAX_RUN_BALLS
    for q, wall in zip(p[::7], t[::7], strict=True):
        held = [b["thickness"] for b in run["bands"] if np.linalg.norm(b["at"] - q, axis=1).min() <= b["radius"] + 1e-9]
        assert held and min(held) <= wall + 1e-9


def test_thin_spots_gives_a_group_with_no_edge_as_a_run_and_a_few_readings_as_a_spot():
    p, t = _ridge()
    lone = np.array([[30.0, 80.0, 0.0], [30.3, 80.2, 0.0]])
    rng = np.random.default_rng(9)
    rest = np.c_[rng.random(2000) * 60.0, 45.0 + rng.random(2000) * 30.0, np.zeros(2000)]
    rest = rest[np.linalg.norm(rest[:, :2] - [30.0, 80.0], axis=1) > 4.0]
    points, readings = np.vstack([p, lone, rest]), np.r_[t, [0.5, 0.5], np.full(len(rest), 3.0)]
    found = ff.thin_spots(points, readings, float(np.median(readings)), spacing=SPACING)
    assert len(found["runs"]) == 1 and found["runs"][0]["readings"] == len(p)
    assert len(found["spots"]) == 1 and found["spots"][0]["thickness"] == pytest.approx(0.5)


def test_the_plan_holds_each_band_of_a_run_inside_its_balls_and_says_it_by_the_run():
    rec = {"bodies": 1, "thickness": {"min_mm": 0.4, "face": "Face_7"}, "hot_spots": [],
           "faces": {"Face_7": {"kind": "cylinder", "thickness_min_mm": 0.4, "thickness_wall_mm": 2.0,
                                "thin_runs": [{"readings": 60, "bands": [
                                    {"thickness_mm": 0.4, "reach_mm": 1.0, "radius_mm": 1.0,
                                     "at_mm": [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [2.0, 0.0, 0.0]]},
                                    {"thickness_mm": 0.6, "reach_mm": 3.0, "radius_mm": 4.0,
                                     "at_mm": [[0.0, 0.0, 0.0], [2.0, 0.0, 0.0]]},
                                    {"thickness_mm": 2.5, "reach_mm": 9.0, "radius_mm": 9.0, "at_mm": [[1.0, 0.0, 0.0]]}]}]}}}
    zs = [z for z in P.zones(rec) if z.get("run")]
    assert [z["id"] for z in zs] == ["R7_1_1_1", "R7_1_1_2", "R7_1_1_3", "R7_1_2_1", "R7_1_2_2"]   # (2.5 mm: the face's own wall)
    assert {z["kind"] for z in zs} == {"wall_spot"} and {z["rule"] for z in zs} == {"PLAN-fea-43"}
    assert zs[0]["size_m"] == pytest.approx(0.2e-3) and zs[3]["size_m"] == pytest.approx(0.3e-3)
    assert zs[3]["radius_m"] == pytest.approx(4e-3) and zs[1]["at_m"] == pytest.approx([1e-3, 0.0, 0.0])
    # one group of balls on the face, each at its band's size, none linked to its neighbour as loose spots are
    groups = [g for g in SF.group_zones(zs) if g.get("balls")]
    assert len(groups) == 1 and len(groups[0]["balls"]) == 5 and groups[0]["links"] == []
    assert sorted(set(groups[0]["ball_sizes"])) == pytest.approx([0.2e-3, 0.3e-3])


def test_a_thin_strip_that_only_crosses_an_edge_is_no_taper_along_it():
    """The wall must thin TOWARDS the edge: a strip thin on a line that meets the edge square on (a bore just under a
    face, met by the face's end edge) kept its thinnest wall 5 mm in from that edge, over walls 20 times thicker."""
    rng = np.random.default_rng(5)
    p = np.c_[41.0 + rng.random(300) * 18.0, 0.2 + rng.random(300) * 4.8, np.zeros(300)]
    wall = 0.5 + 0.12 * (p[:, 0] - 50.0) ** 2             # thinnest on the line x = 50, whatever the distance y
    runs, used = ff.taper_runs(p, wall, _edge_along_x(), SPACING)
    assert runs == [] and not used.any()
    # ... and is a run round that line instead (PLAN-fea-43)
    run = ff.thin_run(p, wall, SPACING)
    assert run is not None and np.abs(run["bands"][0]["at"][:, 0] - 50.0).max() < 1.5


def test_a_strip_thin_by_different_amounts_along_it_is_no_run():
    """The distance from the thinnest part must tell the wall: on a long strip whose wall goes up and down along it,
    a band would hold the thinnest wall far along the strip (a 170 mm ball seen on a 700 mm blade)."""
    rng = np.random.default_rng(3)
    p = np.c_[rng.uniform(0, 300, 200), rng.uniform(0, 4, 200), np.zeros(200)]
    assert ff.thin_run(p, rng.uniform(1.0, 4.0, 200), SPACING) is None
