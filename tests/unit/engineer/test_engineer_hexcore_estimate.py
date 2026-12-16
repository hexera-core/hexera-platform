# Responsibility: The hex core's cell estimate the engineer plans and answers "about N cells" from (16 Dec: the formula wing was planned at 2.07 M and built 4.81 M), and each refinement region's row saying the largest cell inside against the ask, where the misses sit and the cube the hex core can build there.
# Boundaries: pure plan dictionaries and a synthetic scene; no mesher runs.
# Collaborates with: meshpipeline.engineer.routes.hexcore.
from __future__ import annotations

import numpy as np

from meshpipeline.engineer.routes import hexcore as H


def _plan(**kw):
    p = {"wall_m": 0.006, "far_m": 0.192, "min_m": 0.0005, "growth_rate": 0.2, "layers": 5, "first_m": 1e-4,
         "layer_growth": 1.2, "wall_area_m2": 0.0425, "edge_m": 0.4, "curvature_points": 48,
         "domain_min": [-0.5, -0.5, -0.5], "domain_max": [1.5, 0.5, 0.5]}
    p.update(kw)
    return p


def test_a_region_is_counted_at_the_cube_it_really_gets_not_at_its_ask():
    # the hex core halves its cubes from the coarsest (192 mm here): 10 mm asked is built at 6 mm, about 4.6x the cells
    p = _plan(regions=[{"box": [0, 0, 0, 0.2, 0.2, 0.2], "m": 0.010}])
    assert abs(H.region_cube_mm(p, 10.0) - 6.0) < 1e-9
    assert abs(H.region_cubes(p) - 0.008 / 0.006 ** 3) < 2
    assert H.region_cubes(p) > 4 * H.region_cells(p["regions"])


def test_nested_boxes_are_not_counted_twice():
    inner = {"box": [0, 0, 0, 0.1, 0.1, 0.1], "m": 0.006}
    outer = {"box": [0, 0, 0, 0.2, 0.2, 0.2], "m": 0.012}
    both = H.region_cubes(_plan(regions=[outer, inner]))
    alone = 0.001 / 0.006 ** 3 + (0.008 - 0.001) / 0.012 ** 3
    assert abs(both - alone) < 2


def test_the_estimate_counts_every_part_and_grows_as_the_wall_cell_shrinks():
    p = _plan()
    e = H.hexcore_estimate(p)
    assert e["cells"] == int(e["wall_triangles"] * (5 + H.AIR_PER_WALL_TRI) + e["cubes"] + e["region_cubes"])
    assert H.hexcore_estimate(_plan(wall_m=0.003))["cells"] > 2 * e["cells"]


def test_a_count_target_finds_the_wall_cell_on_the_hex_core_count():
    p = _plan()
    target = 1_000_000
    h = H._wall_for_count(p, target)
    got = H.hexcore_estimate({**p, "wall_m": h})["cells"]
    assert abs(got - target) / target < 0.02


def test_curvature_makes_more_wall_triangles_than_the_plain_count(tmp_path):
    # a cylinder of radius 5 mm, 100 mm long, as CAD triangles: 48 points per circle make ~0.65 mm cells round it
    n, m = 64, 40
    th = np.linspace(0, 2 * np.pi, n, endpoint=False)
    z = np.linspace(0, 0.1, m) * 1e3
    X = np.array([[5 * np.cos(a), 5 * np.sin(a), zz] for zz in z for a in th])
    T = []
    for j in range(m - 1):
        for i in range(n):
            a, b, c, d = j * n + i, j * n + (i + 1) % n, (j + 1) * n + i, (j + 1) * n + (i + 1) % n
            T += [[a, b, d], [a, d, c]]
    np.savez(tmp_path / "scene.npz", X=X, T=np.array(T), F=np.ones(len(T), dtype=np.int64))
    p = _plan(wall_area_m2=2 * np.pi * 0.005 * 0.1, edge_m=0.0)
    curved = H.curved_wall_triangles(p, tmp_path / "scene.npz")
    plain = p["wall_area_m2"] / (0.433 * 0.006 ** 2)
    assert curved > 10 * plain


def test_a_region_row_says_the_largest_cell_where_the_misses_sit_and_the_cube_it_can_build():
    reg = {"id": "C2", "asked_mm": 10.0, "cube_mm": 6.0, "over_asked_pct": 0.01, "over_at_edge_pct": 100.0,
           "held": True, "built": {"count": 129378, "max": 12.25}}
    w = H.region_built_words(reg)
    assert "largest cell inside is 12.2 mm against 10 mm asked" in w
    assert "sit at its edges" in w
    assert "steps cube sizes by halves" in w and "6 mm" in w
    fine = H.region_built_words({**reg, "asked_mm": 5.0, "cube_mm": 6.0})
    assert "finest cube is the wall cell, 6 mm" in fine
