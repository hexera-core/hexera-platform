# Responsibility: Verify the internal hex core plan tells the truth: its estimate counts the wall the route meshes and
# the sharp edges' finer bands (PLAN-cfd-907), its size points reach the whole wall (CFDREQ-911), a wall resolved
# where wall functions were only our default is said in plain words (CFDREQ-909), and the y+ row says the stack as
# built.
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import internal_plan as IP
from meshpipeline.engines.bodyfit import plan as P


def _cube(s: float = 1.0):
    v = np.array([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)], float) * s
    f = np.array([(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5),
                  (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)])
    return v, f


def test_the_sharp_edges_of_a_box_are_its_twelve_edges():
    v, f = _cube(2.0)
    mid, length = IP.sharp_edges(v, f)
    assert len(length) == 12 and float(length.sum()) == pytest.approx(24.0)


def test_sharp_edges_add_wall_triangles_finer_than_the_wall():
    v, f = _cube(0.1)
    edges = IP.sharp_edges(v, f)
    h = np.full(len(v), 0.01)
    assert IP.edge_band_triangles(edges, v, h, floor=0.001) > 0.0
    assert IP.edge_band_triangles(None, v, h, floor=0.001) == 0.0
    assert IP.edge_band_triangles(edges, v, h, floor=0.01) == 0.0          # the edge cell is the wall cell: no band


def _grid(n: int = 6, size: float = 0.05):
    xs = np.linspace(0.0, size, n)
    pts = np.array([(x, y, 0.0) for y in xs for x in xs])
    faces = []
    for j in range(n - 1):
        for i in range(n - 1):
            a = i + n * j
            faces += [(a, a + 1, a + n + 1), (a, a + n + 1, a + n)]
    return pts, np.array(faces)


def _sizes(**kw):
    pts, faces = _grid()
    args = {"points": pts, "faces": faces, "radius": np.full(len(pts), 0.01), "port_diameters": [0.02],
            "volume_m3": 1e-5, "wall_area_m2": 0.0025, "layers": 5, "cell_limit": 10_000_000}
    args.update(kw)
    return IP.make_sizes(**args)


def test_the_estimate_counts_the_whole_wetted_wall():
    small, whole = _sizes(), _sizes(wall_area_m2=0.0025 * 2.5)
    assert whole["estimated_cells"] > 2.0 * small["estimated_cells"] - small["volume_cells"]
    assert whole["wall_triangles"] > 2.0 * small["wall_triangles"]


def test_wall_the_plan_points_miss_gets_sizes_by_the_same_rule():
    pts, _f = _grid()
    far = np.array([(0.3, 0.0, 0.0), (0.31, 0.0, 0.0)])
    miss = IP.uncovered(pts, np.vstack([pts[:3], far]))
    assert list(miss) == [3, 4]
    s = _sizes(extra=(far, np.array([0.01, 0.005])))
    assert s["extra_sizes"][0] == pytest.approx(float(np.median(s["sizes"])))
    assert s["extra_sizes"][1] < s["extra_sizes"][0]
    assert _sizes()["extra_sizes"] is None


def _ask(**kw):
    base = {"treatment": "functions", "fallback": None, "how": {"visc_m": 1.846e-5}, "y_plus": 50.0,
            "treatment_said": False}
    base.update(kw)
    return SimpleNamespace(**base)


def test_a_resolved_wall_where_wall_functions_were_our_default_is_said():
    words = IP.wall_switch_words(_ask(), {"treatment": "resolved", "first_m": 1.846e-5})
    assert words == ("The passage is too narrow for wall-function cells; the wall is resolved instead (first layer "
                     "0.0185 mm high, y+ estimate of about 1): use a low-Re wall treatment in your solver.")


@pytest.mark.parametrize("ask, lay", [
    (None, {"treatment": "resolved", "first_m": 1e-5}),
    (_ask(), {"treatment": "functions", "first_m": 1e-3}),
    (_ask(treatment_said=True), {"treatment": "resolved", "first_m": 1e-5}),       # typed: its own row says it
    (_ask(fallback={"why": "laminar"}), {"treatment": "resolved", "first_m": 1e-5}),
    (_ask(treatment="resolved"), {"treatment": "resolved", "first_m": 1e-5}),
])
def test_no_switch_is_said_where_there_was_none(ask, lay):
    assert IP.wall_switch_words(ask, lay) == ""


def test_the_plan_line_carries_the_switch():
    plan = {"cells_across": 13, "h_narrow_m": 0.0016, "h_max_m": 0.0025, "layer_words": "15 layers",
            "estimated_cells": 290_000, "wall_switch_words": "The passage is too narrow."}
    assert IP.plan_words(plan).endswith("about 290,000 cells. The passage is too narrow.")


def test_the_y_plus_row_says_the_stack_as_built():
    from meshpipeline.engines.cfd_requirements import Ask
    ask = Ask({"layers": {"y_plus": 50.0, "treatment": "functions"},
               "physics": {"fluid": "water", "velocity_ms": 1.0, "flow": "internal"},
               "rows": [{"id": "c1", "field": "layers:y_plus", "asked": "y+ of about 50"}]}, "bodyfit")
    lay = P.layer_plan(ask, 0.002, 0.032, "the inlet's hydraulic diameter", cap_rel=IP.TET_FIRST_CAP_REL)
    row = ask.rows["c1"]
    assert lay["treatment"] == "resolved"
    assert row["layers"] == lay["layers"] and f"{lay['layers']} layers, each" in row["built"]


def test_the_stack_is_planned_under_the_builders_flat_top_rule():
    # CFDREQ-915: route iP lowers a column whose top layer is over 0.45 of its face's width (0.66 of the triangle):
    # the plan's first-layer cap and its top layer stay under that, so the first layer is built as planned
    from meshpipeline.engines.bodyfit import prism_layers as PL
    assert IP.TOP_FIT_REL == pytest.approx(PL.LOCAL_PLAN_MARGIN * PL.FLAT_TOP * np.sqrt(IP.TRI_AREA_PER_H2))
    assert IP.TOP_FIT_REL < IP.TET_FIRST_CAP_REL
    # the bend reducer's plan: 2.207 mm first layer, 5 layers growing 1.2 (top 4.58 mm) under 10 mm cells
    n = P.fit_top(2.207e-3, 10e-3, 5, 1.2, IP.TOP_FIT_REL)
    assert n == 2 and 2.207e-3 * 1.2 ** (n - 1) <= IP.TOP_FIT_REL * 10e-3
    assert P.fit_top(2.207e-3, 10e-3, 1, 1.2, IP.TOP_FIT_REL) == 1          # never under one layer
    assert P.fit_top(1e-5, 2e-3, 15, 1.22, IP.TOP_FIT_REL) == 15            # a resolved stack that fits is kept


def test_wall_functions_kept_with_a_lowered_first_layer_say_the_first_cell_built():
    # CFDREQ-915's exception: the exhaust's 1.312 mm layer under 2.917 mm cells is built at about 0.864 mm (y+ ~23)
    ask = _ask(how={"visc_m": 1.312e-3 / (2 * 34.8)})
    words = IP.thin_first_words(ask, {"treatment": "functions", "first_m": 1.312e-3, "layers": 1, "growth": 1.2},
                                2.917e-3)
    assert "only about 0.864 mm" in words and "y+ estimate of about 23 - under 30" in words and "resolved wall" in words
    fits = {"treatment": "functions", "first_m": 0.5e-3, "layers": 1, "growth": 1.2}
    assert IP.thin_first_words(ask, fits, 2.917e-3) == ""
    assert IP.thin_first_words(ask, {**fits, "treatment": "resolved"}, 2.917e-3) == ""
    assert words.endswith(IP.THIN_FIRST_WAY_OUT)


def test_the_result_says_the_lowered_first_layer_once_as_measured(monkeypatch):
    """CFDREQ-915 + CFDREQ-new11: on the result the y+ row says the first layer MEASURED (the census's median and
    spread over the whole wall) and the way out - not the plan's estimate of it a second time."""
    from meshpipeline.engines import cfd_requirements as CR
    plan_words = IP.thin_first_words(_ask(how={"visc_m": 1.312e-3 / (2 * 34.8)}),
                                     {"treatment": "functions", "first_m": 1.312e-3, "layers": 1, "growth": 1.2},
                                     2.917e-3)
    p = {"status": "nearest", "first_m": 1.312e-3, "y_plus_expected": 34.8, "way_out": IP.THIN_FIRST_WAY_OUT,
         "built": f"1 layers growing 1.2, the first 1.312 mm high; {plan_words}"}
    monkeypatch.setattr(CR, "_first_layer_facts", lambda *_a: ({"applied": True, "measured": 1.312e-3,
                                                                "first_cell_m": 0.85e-3}, 100.0))
    q = {"layer_first_layer_m": 0.86e-3, "layer_first_layer_p10_m": 0.80e-3, "layer_first_layer_p90_m": 0.90e-3,
         "layer_first_layer_area_pct": 100.0}
    row = CR._y_plus_row(None, {"layers": {"y_plus": 50.0}}, q, p)
    said = row["delivered"]
    assert said.startswith("measured on the built mesh, the first layer is 0.86 mm (median), 0.8 mm to 0.9 mm over "
                           "most of the wall, so its centre sits at a y+ estimate of about 23"), said
    assert said.endswith(IP.THIN_FIRST_WAY_OUT) and "only about" not in said and row["met"] is False, said
    # with no census figures the row reads as before
    row = CR._y_plus_row(None, {"layers": {"y_plus": 50.0}}, {}, p)
    assert row["delivered"].startswith("on the built mesh the wall's first cell is 0.85 mm (median)")
