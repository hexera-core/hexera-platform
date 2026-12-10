"""AILOOP-12: the founder's eye - washers (one concentric ring, in proportion, rows settled, no 2:1 rows) and panels laid as rows."""
from __future__ import annotations

import math

import numpy as np

from meshpipeline.engines import shell_ai_find as F
from meshpipeline.engines import shell_ai_look as LK
from meshpipeline.engines import shell_ai_pictures as P
from meshpipeline.engines.shell_mesh import ShellMesh


def _mesh(xyz, quads, trias=()) -> ShellMesh:
    quads = np.asarray(quads, dtype=np.int64).reshape(-1, 4)
    trias = np.asarray(trias, dtype=np.int64).reshape(-1, 3)
    n = len(quads) + len(trias)
    return ShellMesh(xyz=np.asarray(xyz, dtype=float), quads=quads, trias=trias, wall=np.ones(n),
                     mid=["Mid_1"] * n, part=["Part_1"] * n)


def grid(xs, ys, *, drop=(), split=()) -> ShellMesh:
    """A flat grid on the node lines xs, ys (mm); cells in `drop` left out, in `split` made two triangles."""
    nx = len(xs)
    xyz = [(x, y, 0.0) for y in ys for x in xs]
    quads, trias = [], []
    for j in range(len(ys) - 1):
        for i in range(nx - 1):
            q = [j * nx + i, j * nx + i + 1, (j + 1) * nx + i + 1, (j + 1) * nx + i]
            if (i, j) in drop:
                continue
            if (i, j) in split:
                trias += [[q[0], q[1], q[2]], [q[0], q[2], q[3]]]
            else:
                quads.append(q)
    used = sorted({x for el in quads + trias for x in el})
    remap = {old: k for k, old in enumerate(used)}
    return _mesh([xyz[u] for u in used], [[remap[x] for x in q] for q in quads],
                 [[remap[x] for x in t] for t in trias])


def boxed_washer(r: float = 3.0, *, rings: int = 1, split=(), radii=None, R: float | None = None) -> ShellMesh:
    """A 24 x 24 mm panel of 2 mm cells, the middle 8 x 8 mm block holding a round hole of radius r with ONE ring
    from the rim out to the block's 16 nodes (straight spokes); `rings` > 1 stacks thin rings inside it. R=None: the
    ring is fanned out to the square block (rejected look); R: the block's nodes are put on a circle of radius R and
    the rows round it relaxed to blend into the grid (the founder's concentric washer)."""
    xs = [2.0 * i for i in range(13)]
    m = grid(xs, xs, drop={(i, j) for i in range(4, 8) for j in range(4, 8)}, split=split)
    X = [tuple(p) for p in m.xyz]
    c = np.array([12.0, 12.0])
    d = np.abs(np.asarray(m.xyz)[:, :2] - c).max(axis=1)
    box = sorted((i for i in range(len(X)) if abs(d[i] - 4.0) < 1e-9),
                 key=lambda i: math.atan2(X[i][1] - c[1], X[i][0] - c[0]))
    ang = [math.atan2(X[i][1] - c[1], X[i][0] - c[0]) for i in box]
    quads = [list(q) for q in m.quads]
    if R is not None:
        P0 = np.asarray(X, dtype=float)
        for i, a in zip(box, ang, strict=True):
            P0[i] = (c[0] + R * math.cos(a), c[1] + R * math.sin(a), 0.0)
        nb: dict[int, set[int]] = {}
        for q in quads:
            for k in range(4):
                nb.setdefault(q[k], set()).update((q[k - 1], q[(k + 1) % 4]))
        free = [i for i in nb if i not in box and 0 < d[i] < 12.0 - 1e-9 and d[i] <= 9.0]
        for _ in range(30):
            for i in free:
                P0[i] = P0[sorted(nb[i])].mean(axis=0)
        X = [tuple(p) for p in P0]
    outer = box
    radii = radii or [r + 0.4 * k for k in range(rings - 1, -1, -1)]   # (more than one: thin rings at the rim)
    for rad in radii:
        inner = []
        for a in ang:
            X.append((c[0] + rad * math.cos(a), c[1] + rad * math.sin(a), 0.0))
            inner.append(len(X) - 1)
        n = len(outer)
        quads += [[outer[k], outer[(k + 1) % n], inner[(k + 1) % n], inner[k]] for k in range(n)]
        outer = inner
    return _mesh(X, quads, np.asarray(m.trias).reshape(-1, 3))


def test_one_concentric_washer_blending_to_the_grid_is_clean():
    # (the founder's target: one concentric ring, its outer edge a circle, the rows bending gently to meet it)
    f = F.find(boxed_washer(R=4.6))
    assert len(f.holes) == 1
    w = f.washers["H1"]
    assert w.rings == 1 and len(w.corners) == 4               # (four forced five-quad nodes next to the ring)
    assert w.flags == [] and f.holes[0].look == []
    assert f.summary["irregular_inside_nodes"] == 0          # (the forced nodes are no knots, not dotted)
    assert 0.6 <= w.size_ratio <= 1.3 and w.aspect <= 1.6 and w.twisted == 0
    assert w.depth_spread <= LK.CONC_DEPTH and w.round_spread <= LK.CONC_ROUND
    assert not f.summary["panels_not_rows"]
    assert not any(r.kind == "panel_rows" for r in f.regions)


def test_a_ring_fanned_out_to_a_square_box_is_not_concentric():
    f = F.find(boxed_washer())
    w = f.washers["H1"]
    assert w.rings == 1 and "not_concentric" in w.flags and w.round_spread > LK.CONC_ROUND
    assert f.summary["holes_not_concentric"] == ["H1"]
    assert any("not concentric" in s for r in f.regions for s in r.facts)


def test_a_layer_fanned_from_the_ring_to_a_square_box_is_flagged():
    # (one ring of near-square cells at the rim, then a layer fanned out to the box's square: slivers at the
    # sides, long diagonals at the corners - rejected by the founder)
    f = F.find(boxed_washer(radii=[3.2, 2.2]))
    w = f.washers["H1"]
    assert w.rings == 1 and w.box_layer and "fanned_box" in w.flags
    assert f.summary["holes_fanned_box"] == ["H1"] and f.holes[0].rings == 1


def test_a_stack_of_thin_rings_is_too_many_rings_and_out_of_proportion():
    f = F.find(boxed_washer(rings=3, R=4.6))
    w = f.washers["H1"]
    assert w.rings == 3 and not w.box_layer
    assert "extra_rings" in w.flags and "washer" in w.flags
    assert f.summary["holes_too_many_rings"] == ["H1"]
    r = next(r for r in f.regions if "H1" in r.holes)
    assert set(r.tints["extra_rings"]) and any("too many rings" in s for s in r.facts)
    assert any("Close-up colours" in s for s in r.facts)


def test_rings_the_user_asked_for_are_not_too_many():
    f = F.find(boxed_washer(rings=2, R=4.6), asked_rings=2)
    assert "extra_rings" not in f.washers["H1"].flags
    assert LK.rings_asked("please put two rings round every hole") == 2
    assert LK.rings_asked("washer layers: 3") == 3
    assert LK.rings_asked("fine mesh near the bolts") is None


def test_a_knot_near_the_washer_means_the_rows_have_not_settled():
    # (two triangles in the first row outside the washer: their nodes are knots, not forced quad nodes)
    f = F.find(boxed_washer(split={(8, 5)}, R=4.6))
    w = f.washers["H1"]
    assert "unsettled" in w.flags and w.stray
    assert f.summary["holes_rows_not_settled"] == ["H1"]


def test_two_to_one_cells_next_to_a_washer_are_a_transition_row():
    base = boxed_washer()
    X = np.asarray(base.xyz).copy()
    # squeeze the column just right of the box to half width: its cells meet 3 mm wide ones at a 2:1 step
    X[np.isclose(X[:, 0], 18.0), 0] = 17.0
    f = F.find(_mesh(X, base.quads))
    assert "transition" in f.washers["H1"].flags


def test_a_disproportionate_panel_with_no_triangle_is_one_panel_area():
    xs = [0.0]
    for i in range(12):
        xs.append(xs[-1] + (0.5 if i % 2 else 3.0))          # thin and wide columns side by side
    ys = [2.0 * j for j in range(9)]
    f = F.find(grid(xs, ys))
    assert f.summary["trias"] == 0
    pl = f.panels[0]
    assert "stretched" in pl.flags and "size_jump" in pl.flags
    regs = [r for r in f.regions if r.kind == "panel_rows"]
    assert len(regs) == 1 and len(regs[0].elements) == 12 * 8          # the whole panel, not a small box
    assert any("PANEL NOT LAID AS ROWS" in s for s in regs[0].facts)


def test_a_paved_panel_folds_its_hole_and_spots_into_one_area():
    xs = [2.0 * i for i in range(15)]
    split = {(i, j) for i in range(1, 13, 3) for j in range(1, 13, 4)}
    f = F.find(grid(xs, xs, drop={(7, 7)}, split=split))
    assert "irregular" in f.panels[0].flags
    kinds = [r.kind for r in f.regions]
    assert kinds.count("panel_rows") == 1 and "hole" not in kinds and "box" not in kinds
    assert "H1" in next(r for r in f.regions if r.kind == "panel_rows").holes


def test_wandering_rows_are_flagged_on_an_open_panel():
    xs = [2.0 * i for i in range(13)]
    m = grid(xs, xs)
    X = np.asarray(m.xyz).copy()
    X[:, 1] += 1.2 * np.sin(X[:, 0] * 1.4) * (X[:, 1] > 0) * (X[:, 1] < 24)
    f = F.find(_mesh(X, m.quads))
    assert "bent_rows" in f.panels[0].flags


def test_flag_tints_change_the_close_up():
    f = F.find(boxed_washer(rings=3))
    r = next(r for r in f.regions if "H1" in r.holes)
    cam = P.close_camera(r)
    m = boxed_washer(rings=3)
    a = P.render_mesh(m, cam, tint=r.elements, flags=r.tints, px=200)
    b = P.render_mesh(m, cam, tint=r.elements, px=200)
    assert a and b and a != b


# ------------------------------------------------------------------------------------------------ the loop's order
def test_panels_go_first_and_get_only_a_panel_tool():
    from meshpipeline.engines import shell_ai_loop as L
    assert L.KIND_ORDER["panel_rows"] < L.KIND_ORDER["hole"] < L.KIND_ORDER["box"]
    xs = [0.0]
    for i in range(12):
        xs.append(xs[-1] + (0.5 if i % 2 else 3.0))
    m = grid(xs, [2.0 * j for j in range(9)])
    f = F.find(m)
    r = next(r for r in f.regions if r.kind == "panel_rows")
    menu = {"remesh_free": {"args": {}}, "smooth": {"args": {}}, "panel_grid": {"args": {}},
            "remesh_rows": {"args": {}}}
    assert L.precheck("remesh_free", r, f, m, {}, "p", toolbox_menu=menu)
    assert L.precheck("smooth", r, f, m, {}, "p", toolbox_menu=menu)
    # (a panel with no hole: rows by remesh_rows; the panel grid is for a panel with holes)
    assert "no hole" in L.precheck("panel_grid", r, f, m, {}, "p", toolbox_menu=menu)
    assert L.precheck("remesh_rows", r, f, m, {}, "p", toolbox_menu=menu) == ""
    assert L.panel_tool("set_hole_rings", {"args": {"whole_panel": {"type": "bool"}}})


def test_a_panel_with_a_hole_is_offered_the_panel_grid():
    from meshpipeline.engines import shell_ai_loop as L
    xs = [2.0 * i for i in range(15)]
    m = grid(xs, xs, drop={(7, 7)}, split={(i, j) for i in range(1, 13, 3) for j in range(1, 13, 4)})
    f = F.find(m)
    r = next(r for r in f.regions if r.kind == "panel_rows")
    menu = {"panel_grid": {"whole_panel": True, "args": {}}, "remesh_rows": {"args": {}}}
    assert r.holes and L.precheck("panel_grid", r, f, m, {}, "p", toolbox_menu=menu) == ""
    assert L.precheck("remesh_rows", r, f, m, {}, "p", toolbox_menu=menu)


def test_remesh_free_is_not_offered_on_a_hole_area():
    from meshpipeline.engines import shell_ai_loop as L
    m = boxed_washer(rings=3)
    f = F.find(m, panel_areas=False)
    r = next(r for r in f.regions if r.kind == "hole")
    assert "paves" in L.precheck("remesh_free", r, f, m, {}, "p", toolbox_menu={"remesh_free": {}})


def test_the_menu_offers_one_ring_unless_more_were_asked():
    from meshpipeline.engines import shell_ai_loop as L
    menu = {"set_hole_rings": {"args": {"rings": {"type": "int", "range": "1-4", "use_when": "x"}}}}
    assert L.one_ring_menu(menu, None)["set_hole_rings"]["args"]["rings"]["range"] == "1-1"
    assert L.one_ring_menu(menu, 2)["set_hole_rings"]["args"]["rings"]["range"] == "1-2"
    assert menu["set_hole_rings"]["args"]["rings"]["range"] == "1-4"          # (the toolbox's own menu untouched)


def test_an_edit_that_adds_rings_or_knots_is_refused():
    from meshpipeline.engines import shell_ai_loop as L
    one, three = F.find(boxed_washer(R=4.6)), F.find(boxed_washer(rings=3, R=4.6))
    assert "adds a ring" in L.look_refusal(one, three)
    assert L.look_refusal(three, one) == ""
    xs = [2.0 * i for i in range(13)]
    clean, knotty = F.find(grid(xs, xs)), F.find(grid(xs, xs, split={(3, 3), (8, 8)}))
    assert "regular nodes" in L.look_refusal(clean, knotty)
    assert L.look_refusal(knotty, clean) == ""


def test_two_even_concentric_layers_are_one_washer_where_one_ring_cannot_be_square():
    # (the founder's decision, 2026-12-10: one ring by default; two even layers only where one ring as deep could
    # not give near-square cells)
    f = F.find(boxed_washer(R=4.6, radii=[3.5, 2.4]))
    w = f.washers["H1"]
    assert w.rings == 2 and w.even_two and w.layer_ratio <= LK.EVEN_LAYERS
    assert w.one_aspect > LK.WASHER_ASPECT and w.two_needed
    assert "extra_rings" not in w.flags and "washer" not in w.flags and not f.summary["holes_too_many_rings"]


def test_two_layers_where_one_ring_would_be_square_are_a_stack():
    w = F.find(boxed_washer(R=4.6, radii=[3.8, 3.0])).washers["H1"]
    assert w.even_two and w.one_aspect <= LK.WASHER_ASPECT and not w.two_needed
    assert "extra_rings" in w.flags and any("one ring would already be near square" in s for s in w.words())


def test_uneven_layers_and_three_rings_are_still_a_stack():
    uneven = F.find(boxed_washer(R=4.6, radii=[3.3, 3.0])).washers["H1"]
    assert uneven.rings == 2 and not uneven.even_two and "extra_rings" in uneven.flags
    three = F.find(boxed_washer(rings=3, R=4.6)).washers["H1"]
    assert three.rings == 3 and "extra_rings" in three.flags


def test_the_keep_step_takes_two_layers_only_where_one_ring_cannot_be_square():
    from meshpipeline.engines import shell_ai_loop as L
    one = F.find(boxed_washer(R=4.6))
    assert L.look_refusal(one, F.find(boxed_washer(R=4.6, radii=[3.5, 2.4]))) == ""
    assert "adds a ring" in L.look_refusal(one, F.find(boxed_washer(R=4.6, radii=[3.8, 3.0])))
    assert "adds a ring" in L.look_refusal(one, F.find(boxed_washer(R=4.6, radii=[3.3, 3.0])))
    assert "adds a ring" in L.look_refusal(one, F.find(boxed_washer(rings=3, R=4.6)))
    assert "square box" in L.look_refusal(one, F.find(boxed_washer(radii=[3.2, 2.2])))
    assert "not concentric" in L.look_refusal(one, F.find(boxed_washer()))


def test_the_menu_offers_one_ring_by_default_and_two_layers_only_where_needed():
    from meshpipeline.engines import shell_ai_loop as L
    tool_wl = {"type": "int | dict", "range": "1-2", "about": "by rim node id"}
    menu = {"set_hole_rings": {"args": {"rings": {"type": "int", "range": "1-4"}, "washer_layers": tool_wl}},
            "panel_grid": {"whole_panel": True, "args": {"hole": {}, "washer_layers": tool_wl}}}
    got = L.one_ring_menu(menu, None)
    for name in ("set_hole_rings", "panel_grid"):
        a = got[name]["args"]["washer_layers"]
        assert a["range"] == "1-2" and a["default"] == 1 and a["type"] == "int"
        assert "by default" in a["about"] and "near-square" in a["about"] and "user" in a["about"]
    assert got["set_hole_rings"]["args"]["rings"]["range"] == "1-1"
    assert menu["set_hole_rings"]["args"]["washer_layers"] is tool_wl          # (the toolbox's own menu untouched)


def test_the_toolbox_offers_the_panel_grid_and_runs_it_as_a_panel_only_washer():
    from meshpipeline.engines import shell_ai_loop as L
    tb = L.RegionToolBox()
    spec = tb.menu["panel_grid"]
    assert L.panel_tool("panel_grid", spec) and set(spec["args"]) >= {"hole", "washer_layers"}
    assert "panel_only" not in tb.menu["set_hole_rings"]["args"]
    a = L.panel_grid_args({"hole": [1, 2], "washer_layers": 1})
    assert a["panel_only"] and a["rings"] == 1 and a["hole"] == [1, 2]


def test_two_thin_layers_next_to_big_cells_are_out_of_proportion():
    # (even but each under half the panel's cell: a thin washer jumping to big cells is not the look)
    w = F.find(boxed_washer(R=4.6, radii=[4.3, 4.0])).washers["H1"]
    assert w.even_two and w.layer_min < LK.LAYER_MIN and "washer" in w.flags
    assert any("thin" in s for s in w.words())
