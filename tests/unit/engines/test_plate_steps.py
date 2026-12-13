# Responsibility: Pin PLAN-hex7 (11 Dec): a swept section whose straight edges run along two directions at right
# angles - a stepped rectangle, an L, a T - is laid out directly in straight rows with one ring round each hole; a
# step line is a line of the grid, kept straight, and the notch of an L holds no quad. Generated shapes only.
# Boundaries: the layout (engines/plate_ring_grid) is pure; the builds run the product's own model builder.
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines import plate_ring_grid as rg

HEX = {"bodies": {"Part_1": {"treatment": "solid_hex"}}}


def _centres(uv, q):
    return uv[q].mean(axis=1)


def _areas(uv, q):
    p = uv[q]
    x, y = p[:, :, 0], p[:, :, 1]
    return 0.5 * np.abs((x * np.roll(y, -1, axis=1) - np.roll(x, -1, axis=1) * y).sum(axis=1))


def test_a_step_line_is_a_straight_line_of_the_grid():
    uv, q, rec = rg.mesh((0.0, 100.0, 0.0, 60.0), [], 2.0, hard_u=(50.0,))
    assert rec["steps"] == [1, 0] and rec["cells_outside"] == 0
    on = np.abs(uv[:, 0] - 50.0) < 1e-9
    assert on.sum() == 31                                         # a node at every row of the 60 mm side
    u = uv[q][:, :, 0]
    assert not ((u.min(axis=1) < 50.0 - 1e-9) & (u.max(axis=1) > 50.0 + 1e-9)).any()      # no quad across the step
    assert _areas(uv, q).sum() == pytest.approx(6000.0) and rg.corner_min(uv, q) == pytest.approx(1.0)
    # with no step the layout is the layout it was
    a = rg.mesh((0.0, 100.0, 0.0, 60.0), [rg.Circle(30.0, 30.0, 6.0)], 2.0)
    b = rg.mesh((0.0, 100.0, 0.0, 60.0), [rg.Circle(30.0, 30.0, 6.0)], 2.0, hard_u=(), hard_v=(), panels=None)
    assert np.array_equal(a[1], b[1]) and np.allclose(a[0], b[0])


def test_the_notch_of_an_l_holds_no_quad_and_its_edges_stay_straight():
    panels = np.array([[True, True], [True, False]])              # [along u, along v]: the top-right is the notch
    hole = rg.Circle(20.0, 20.0, 5.0)
    uv, q, rec = rg.mesh((0.0, 100.0, 0.0, 80.0), [hole], 2.0, hard_u=(40.0,), hard_v=(40.0,), panels=panels)
    c = _centres(uv, q)
    assert not ((c[:, 0] > 40.0) & (c[:, 1] > 40.0)).any()
    assert _areas(uv, q).sum() == pytest.approx(100 * 80 - 60 * 40 - np.pi * 25.0, rel=2e-3)
    assert len(np.unique(q)) == len(uv)                           # no node left without a quad
    assert rec["rings"][0]["cells_round"] >= 16 and rec["worst_corner"] > 0.5
    # the notch's two edges: every node on them is exactly on them
    used = uv[np.unique(q)]
    edge_v = used[(used[:, 0] > 40.0 - 1e-9) & (used[:, 1] > 40.0 - 1e-9)]
    assert np.all((np.abs(edge_v[:, 0] - 40.0) < 1e-9) | (np.abs(edge_v[:, 1] - 40.0) < 1e-9))


def test_a_ring_never_crosses_a_step_and_a_hole_on_a_step_is_no_layout():
    with pytest.raises(rg.NoLayout):
        rg.mesh((0.0, 100.0, 0.0, 60.0), [rg.Circle(50.0, 30.0, 6.0)], 2.0, hard_u=(50.0,))
    with pytest.raises(rg.NoLayout):                              # a hole in the notch
        rg.mesh((0.0, 100.0, 0.0, 80.0), [rg.Circle(70.0, 60.0, 5.0)], 2.0, hard_u=(40.0,), hard_v=(40.0,),
                panels=np.array([[True, True], [True, False]]))
    with pytest.raises(rg.NoLayout):                              # two steps too near for a row between them
        rg.mesh((0.0, 100.0, 0.0, 60.0), [], 2.0, hard_u=(50.0, 50.3))
    # PLAN-hex15: two steps a quarter of an element apart or more are a narrow row, both lines kept
    uv, _q, _rec = rg.mesh((0.0, 100.0, 0.0, 60.0), [], 2.0, hard_u=(50.0, 50.5))
    assert {50.0, 50.5} <= {round(float(u), 9) for u in uv[:, 0]}
    # a hole beside a step: its ring runs out to the step line, as to an edge of the section
    uv, q, rec = rg.mesh((0.0, 100.0, 0.0, 60.0), [rg.Circle(42.5, 30.0, 5.0)], 2.0, hard_u=(50.0,))
    assert rec["rings"][0]["to_edge"] == ["right"]
    u = uv[q][:, :, 0]
    assert not ((u.min(axis=1) < 50.0 - 1e-9) & (u.max(axis=1) > 50.0 + 1e-9)).any()


def _build(tmp_path, shape, size=2.0):
    from meshpipeline.engines import model_build as MB
    from meshpipeline.engines import plate_prism as pp
    from meshpipeline.engines import solid_shape as SS

    m, rec = MB.build(None, tmp_path, names=["Part_1"], spec_raw=HEX, solids=[pp.solids_of(shape)[0]],
                      whole_size_mm=size)
    return rec["bodies"]["Part_1"], SS.measure(m)


@pytest.mark.parametrize("name", ["stepped_plain", "stepped_block", "l_plate", "t_plate"])
def test_stepped_l_and_t_parts_are_bricks_in_rows_with_no_knot(tmp_path, name):
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from tests.fea_fixtures import _box, _cut, _cyl, _fuse

    if name == "stepped_plain":
        s = _fuse(_box(0, 0, 0, 100, 60, 20), _box(0, 0, 20, 50, 60, 20))
    elif name == "stepped_block":
        s = _fuse(_box(0, 0, 0, 100, 60, 20), _box(0, 0, 20, 50, 60, 20))
        s = _cut(_cut(s, _cyl(25, 30, 0, 6.0, 40.0)), _cyl(75, 30, 0, 6.0, 20.0))
    elif name == "l_plate":
        s = _cut(_box(0, 0, 0, 100, 80, 8), _box(40, 40, 0, 60, 40, 8))
        for x, y in ((20, 20), (80, 20), (20, 60)):
            s = _cut(s, _cyl(x, y, 0, 5.0, 8.0))
    else:
        s = _fuse(_fuse(_box(0, 40, 0, 120, 30, 8), _box(45, 0, 0, 30, 40, 8)), _box(45, 0, 8, 30, 25, 6))
        for x, y in ((15, 55), (105, 55), (60, 55), (60, 12)):
            s = _cut(s, _cyl(x, y, 0, 4.0, 14.0))
    b, sq = _build(tmp_path, s)
    assert b["mesh"] == "swept hexahedra" and b["penta"] == 0 and b["hex_share"] == 1.0
    notes = " ".join(b["flat_notes"])
    assert "PLAN-hex7" in notes and "free quads" not in notes
    assert abs(b["mesh_volume_mm3"] / b["cad_volume_mm3"] - 1.0) < 2e-3
    fig = sq["figures"]
    assert sq["invalid"] == 0 and sq["past_any"] == 0             # every brick inside every shape limit
    assert fig["max_angle_quad"]["worst"] < 126.0 and fig["scaled_jacobian_brick"]["worst"] > 0.78
    if name == "stepped_plain":                                   # nothing but flat faces: nothing but cubes
        assert fig["max_angle_quad"]["worst"] == pytest.approx(90.0) and fig["aspect"]["worst"] == pytest.approx(1.0)


def _corners(uv, q):
    """Each quad's least and greatest corner (degrees) and its longest edge over its shortest."""
    p = uv[q]
    ang = []
    for k in range(4):
        a, b = p[:, k - 1] - p[:, k], p[:, (k + 1) % 4] - p[:, k]
        cos = np.einsum("ij,ij->i", a, b) / (np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1))
        ang.append(np.degrees(np.arccos(np.clip(cos, -1.0, 1.0))))
    ed = np.linalg.norm(p - np.roll(p, 1, axis=1), axis=2)
    return np.min(ang, axis=0), np.max(ang, axis=0), ed.max(axis=1) / ed.min(axis=1)


@pytest.mark.parametrize(("radius", "size"), [(8.0, 1.0), (12.0, 1.0), (16.0, 1.0), (16.0, 0.75), (12.0, 1.5)])
def test_the_ring_round_a_big_hole_is_part_way_square_so_no_corner_is_past_the_limit(radius, size, monkeypatch):
    """PLAN-hex25. A hole many elements in radius: the cells where the rows turn its ring's four corners were 46 to
    28 degrees (limit 45) with the ring's outer side a circle. Part-way square: every corner well inside the limits,
    no long element, and the hole itself still the circle."""
    rect, hole = (0.0, 120.0, 0.0, 80.0), rg.Circle(60.0, 40.0, radius)
    uv, q, rec = rg.mesh(rect, [hole], size)
    lo, hi, long_ = _corners(uv, q)
    assert lo.min() > 50.0 and hi.max() < 130.0 and long_.max() < 4.0
    on_hole = np.abs(np.hypot(uv[:, 0] - 60.0, uv[:, 1] - 40.0) - radius) < 1e-9
    assert int(on_hole.sum()) == rec["rings"][0]["cells_round"]          # the hole's own nodes: on its circle
    assert not (np.hypot(uv[:, 0] - 60.0, uv[:, 1] - 40.0) < radius - 1e-9).any()
    assert abs(_areas(uv, q).sum() - (120.0 * 80.0 - np.pi * radius ** 2)) < 0.01 * np.pi * radius ** 2
    monkeypatch.setattr(rg, "SQUARE_MOST", 0.0)                           # the round ring, as before
    lo_round = _corners(*rg.mesh(rect, [hole], size)[:2])[0]
    assert lo_round.min() < lo.min() - 5.0


def test_a_small_holes_ring_stays_round_and_a_ring_run_out_to_an_edge_is_not_squared(monkeypatch):
    """PLAN-hex25 changes nothing where the ring's outer radius is SQUARE_FROM elements or fewer, nor a ring that
    runs out to an edge (its outer side is that edge already, PLAN-hex9)."""
    assert rg.squareness(4.0 * 2.0, 2.0) == 0.0 and rg.squareness(3.0, 1.0) == 0.0
    assert rg.squareness(14.0, 1.0) == pytest.approx(0.5) and rg.squareness(40.0, 1.0) == rg.SQUARE_MOST
    cases = [((0.0, 120.0, 0.0, 80.0), rg.Circle(60.0, 40.0, 4.0), 2.0),          # 2 elements in radius
             ((0.0, 120.0, 0.0, 80.0), rg.Circle(60.0, 40.0, 6.0), 4.0),
             ((0.0, 120.0, 0.0, 32.0), rg.Circle(60.0, 16.0, 14.0), 1.5)]         # run out to both long edges
    now = [rg.mesh(rect, [c], size) for rect, c, size in cases]
    assert now[2][2]["rings"][0]["to_edge"]
    monkeypatch.setattr(rg, "SQUARE_MOST", 0.0)
    for (rect, c, size), (uv, q, _rec) in zip(cases, now, strict=True):
        uv0, q0, _ = rg.mesh(rect, [c], size)
        assert uv0.shape == uv.shape and np.array_equal(q0, q) and np.allclose(uv0, uv, atol=1e-12)


def test_a_big_hole_near_an_edge_keeps_its_free_ring_and_is_only_wider_where_there_is_room():
    """PLAN-hex25. The wider ring of a big hole is for a hole with room on every side. A hole of radius 20 standing
    2 mm from an edge, 1 mm elements: asked 1.5 elements wide its ring had to run out to the edge and a cell there
    was 14 times as long as wide; it keeps the one-element ring, free and part-way square."""
    near = rg.mesh((0.0, 120.0, 0.0, 80.0), [rg.Circle(60.0, 22.0, 20.0)], 1.0)
    roomy = rg.mesh((0.0, 120.0, 0.0, 80.0), [rg.Circle(60.0, 40.0, 20.0)], 1.0)
    for (uv, q, rec), least in ((near, 1.0), (roomy, 1.5)):
        lo, hi, long_ = _corners(uv, q)
        assert lo.min() > 50.0 and hi.max() < 130.0 and long_.max() < 4.0
        assert not rec["rings"][0]["to_edge"] and rec["rings"][0]["width"][0] == pytest.approx(least, abs=0.05)
    uv, q, rec = rg.mesh((0.0, 120.0, 0.0, 80.0), [rg.Circle(22.0, 22.0, 20.0)], 1.0)      # 2 mm from two edges
    assert _corners(uv, q)[0].min() > 50.0 and not rec["rings"][0]["to_edge"]


@pytest.mark.parametrize(("radius", "room", "both"), [(20.0, 1.6, True), (20.0, 1.2, True), (20.0, 0.8, False),
                                                      (20.0, 1.6, False), (16.0, 1.2, False), (28.0, 1.2, True)])
def test_a_big_hole_whose_ring_runs_out_to_an_edge_has_no_squeezed_columns(radius, room, both, monkeypatch):
    """PLAN-hex26. The block of a ring run out to an edge stood at the middle of its side's nodes - on a hole 20
    elements in radius, 7 elements inside the ring, so 7 grid columns were squeezed into the element beside it (254
    cells past a limit, edge ratio 11) or the rows folded (no layout). It stands at most BLOCK_CROWD elements
    inside now."""
    v = radius + room
    rect = (0.0, 6.0 * radius + 20.0, 0.0, 2.0 * v if both else 3.0 * radius + 12.0)
    hole = rg.Circle(0.5 * rect[1], v, radius)
    uv, q, rec = rg.mesh(rect, [hole], 1.0)
    lo, hi, long_ = _corners(uv, q)
    assert rec["rings"][0]["to_edge"] and lo.min() > 45.0 and hi.max() < 135.0 and long_.max() < 5.0
    assert abs(_areas(uv, q).sum() - (rect[1] * rect[3] - np.pi * radius ** 2)) < 0.01 * np.pi * radius ** 2
    monkeypatch.setattr(rg, "BLOCK_CROWD", 0.0)
    monkeypatch.setattr(rg, "HELD_LAYERS", 10 ** 6)
    try:
        before = _corners(*rg.mesh(rect, [hole], 1.0)[:2])
        assert before[2].max() > long_.max() or before[0].min() < lo.min()      # as it was: a cell worse than any now
    except rg.NoLayout:
        pass                                                                    # ... or no layout at all


def test_a_small_holes_ring_run_out_to_an_edge_is_laid_out_as_before(monkeypatch):
    """PLAN-hex26 changes nothing where the block already stands within BLOCK_CROWD elements of its ring's outermost
    node (a hole of up to about 8 elements in radius)."""
    cases = [((0.0, 60.0, 0.0, 40.0), rg.Circle(30.0, 4.0, 3.0), 1.0), ((0.0, 60.0, 0.0, 11.0), rg.Circle(30.0, 5.5, 5.0), 1.0),
             ((0.0, 100.0, 0.0, 60.0), rg.Circle(50.0, 8.8, 8.0), 1.0), ((0.0, 120.0, 0.0, 80.0), rg.Circle(60.0, 13.0, 12.0), 2.0)]
    now = [rg.mesh(rect, [c], size) for rect, c, size in cases]
    assert all(rec["rings"][0]["to_edge"] for _uv, _q, rec in now)
    monkeypatch.setattr(rg, "BLOCK_CROWD", 0.0)
    monkeypatch.setattr(rg, "HELD_LAYERS", 10 ** 6)
    for (rect, c, size), (uv, q, _rec) in zip(cases, now, strict=True):
        uv0, q0, _ = rg.mesh(rect, [c], size)
        assert uv0.shape == uv.shape and np.array_equal(q0, q) and np.allclose(uv0, uv, atol=1e-12)


@pytest.mark.parametrize(("radius", "room", "both"), [(1.0, 0.25, False), (1.0, 0.3, True), (2.0, 0.25, False),
                                                      (2.0, 0.375, True), (3.0, 0.3, False), (5.0, 0.25, True),
                                                      (5.0, 0.375, False), (8.0, 0.25, False), (8.0, 0.3, True)])
def test_a_strip_a_quarter_of_an_element_thin_between_a_hole_and_an_edge_is_part_of_the_ring(radius, room, both, monkeypatch):
    """PLAN-hex27. A hole under 0.4 of an element from an edge had no row-and-ring layout (the section fell to wedges
    and cells past a limit). The ring runs out to that edge now, one layer in the strip, its corners' spokes steep."""
    v = radius + room
    rect = (0.0, 6.0 * radius + 20.0, 0.0, 2.0 * v if both else 3.0 * radius + 12.0)
    hole = rg.Circle(0.5 * rect[1], v, radius)
    uv, q, rec = rg.mesh(rect, [hole], 1.0)
    lo, hi, long_ = _corners(uv, q)
    assert rec["rings"][0]["to_edge"] and lo.min() > 45.0 and hi.max() < 135.0 and long_.max() < 5.0
    missing = (rect[1] * rect[3] - np.pi * radius ** 2) - _areas(uv, q).sum()    # (the hole is a polygon inside its circle)
    assert -0.08 * np.pi * radius ** 2 < missing <= 1e-9
    monkeypatch.setattr(rg, "RING_MIN", 0.4)
    with pytest.raises(rg.NoLayout):
        rg.mesh(rect, [hole], 1.0)                                              # as it was: no layout


def test_a_hole_nearer_an_edge_than_a_quarter_of_an_element_has_no_ring_and_other_rings_are_as_before(monkeypatch):
    """PLAN-hex27 stops at a quarter of an element, and changes no ring whose strip is 0.4 of an element or more."""
    with pytest.raises(rg.NoLayout):
        rg.mesh((0.0, 40.0, 0.0, 30.0), [rg.Circle(20.0, 3.2, 3.0)], 1.0)
    cases = [((0.0, 60.0, 0.0, 40.0), rg.Circle(30.0, 3.45, 3.0), 1.0), ((0.0, 60.0, 0.0, 11.0), rg.Circle(30.0, 5.5, 5.0), 1.0),
             ((0.0, 100.0, 0.0, 60.0), rg.Circle(50.0, 8.45, 8.0), 1.0), ((0.0, 120.0, 0.0, 80.0), rg.Circle(60.0, 21.0, 20.0), 2.0),
             ((0.0, 120.0, 0.0, 80.0), rg.Circle(60.0, 40.0, 20.0), 2.0)]
    now = [rg.mesh(rect, [c], size) for rect, c, size in cases]
    monkeypatch.setattr(rg, "STRIP_THIN", 0.0)
    monkeypatch.setattr(rg, "RING_MIN", 0.4)
    for (rect, c, size), (uv, q, _rec) in zip(cases, now, strict=True):
        uv0, q0, _ = rg.mesh(rect, [c], size)
        assert uv0.shape == uv.shape and np.array_equal(q0, q) and np.allclose(uv0, uv, atol=1e-12)


def _corner_hole(radius, room_u, room_v):
    rect = (0.0, 6.0 * radius + 16.0, 0.0, 5.0 * radius + 12.0)
    return rect, rg.Circle(radius + room_u, radius + room_v, radius)


@pytest.mark.parametrize(("radius", "room_u", "room_v"), [(1.0, 0.5, 0.5), (1.0, 1.0, 1.0), (2.0, 0.5, 1.2),
                                                          (2.0, 0.3, 1.0), (4.0, 0.8, 1.4), (4.0, 0.3, 0.3),
                                                          (8.0, 1.0, 1.6), (8.0, 0.5, 0.8), (8.0, 0.3, 1.0)])
def test_a_hole_near_a_corner_of_the_section_has_a_ring_run_out_to_both_edges(radius, room_u, room_v, monkeypatch):
    """PLAN-hex29. A hole near two edges that meet had no row-and-ring layout ("a hole stands in a corner of the
    section"). Its ring runs out to both edges now: no corner under 45 or over 135 degrees, no cell 5 times as long
    as wide, the section covered."""
    rect, hole = _corner_hole(radius, room_u, room_v)
    uv, q, rec = rg.mesh(rect, [hole], 1.0)
    lo, hi, long_ = _corners(uv, q)
    assert rec["rings"][0]["to_edge"] == ["left", "bottom"]
    assert lo.min() > 45.0 - 1e-6 and hi.max() < 135.0 and long_.max() < 5.0
    missing = (rect[1] * rect[3] - np.pi * radius ** 2) - _areas(uv, q).sum()    # (the hole is a polygon inside its circle)
    assert -0.08 * np.pi * radius ** 2 < missing <= 1e-9
    monkeypatch.setattr(rg, "CORNER_HOLES", False)
    with pytest.raises(rg.NoLayout):
        rg.mesh(rect, [hole], 1.0)                                              # as it was: no layout


@pytest.mark.parametrize(("radius", "room_u", "room_v"), [(2.0, 0.5, 1.2), (4.0, 0.8, 1.4), (1.0, 1.0, 1.0)])
def test_the_spoke_from_the_sections_corner_halves_that_corner(radius, room_u, room_v):
    """PLAN-hex29: two cells share the section's square corner - 45 degrees each, however unequal the hole's
    distances from the two edges (a radial spoke left one of them 33 to 43 degrees)."""
    rect, hole = _corner_hole(radius, room_u, room_v)
    uv, q, _rec = rg.mesh(rect, [hole], 1.0)
    at = int(np.argmin(np.hypot(uv[:, 0], uv[:, 1])))
    assert np.hypot(*uv[at]) < 1e-12
    cells = q[(q == at).any(axis=1)]
    assert len(cells) == 2
    for cell in cells:
        k = int(np.flatnonzero(cell == at)[0])
        a, b = uv[cell[k - 1]] - uv[at], uv[cell[(k + 1) % 4]] - uv[at]
        deg = np.degrees(np.arccos(a @ b / (np.linalg.norm(a) * np.linalg.norm(b))))
        assert deg == pytest.approx(45.0, abs=1e-6)


def test_a_ring_run_out_to_an_edge_with_no_long_cell_is_laid_out_as_before(monkeypatch):
    """PLAN-hex29 slides, evens and re-layers only a ring that has long cells; a free ring never."""
    cases = [((0.0, 60.0, 0.0, 40.0), rg.Circle(30.0, 4.0, 3.0), 1.0), ((0.0, 60.0, 0.0, 12.0), rg.Circle(30.0, 6.0, 5.0), 1.0),
             ((0.0, 120.0, 0.0, 80.0), rg.Circle(60.0, 40.0, 20.0), 2.0), ((0.0, 120.0, 0.0, 80.0), rg.Circle(25.0, 20.0, 8.0, True, 4.0), 4.0),
             ((0.0, 60.0, 0.0, 40.0), rg.Circle(30.0, 5.5, 4.0, True, 2.5), 1.0), ((0.0, 80.0, 0.0, 40.0), rg.Circle(40.0, 7.0, 6.0), 1.0)]
    now = [rg.mesh(rect, [c], size) for rect, c, size in cases]
    assert not any(k in r for _uv, _q, rec in now for r in rec["rings"]
                   for k in ("slid", "evened", "bore_evened", "layers_planned"))
    for name, off in (("RIM_SLIDE", 0.0), ("HOLE_EVEN", 0.0), ("BORE_EVEN", 0.0), ("RING_RELAYER", False)):
        monkeypatch.setattr(rg, name, off)
    for (rect, c, size), (uv, q, _rec) in zip(cases, now, strict=True):
        uv0, q0, _ = rg.mesh(rect, [c], size)
        assert uv0.shape == uv.shape and np.array_equal(q0, q) and np.allclose(uv0, uv, atol=1e-12)


def test_a_ring_with_long_cells_is_given_the_spacing_and_layers_that_leave_fewest(monkeypatch):
    """PLAN-hex29: a countersunk hole 4 mm from both edges of a corner at 6 mm, swept in layers 4 mm tall: one
    layer left its corner cells 9 mm long and 2 mm wide where the cone takes them (edge ratio 5.66 built). The ring
    takes a second layer and the rim's nodes on the two edges are slid. Off: one layer, as planned."""
    rect, hole = (0.0, 120.0, 0.0, 80.0), rg.Circle(12.0, 12.0, 8.0, True, 4.0)
    _uv, _q, rec = rg.mesh(rect, [hole], 6.0, high=4.0)
    ring = rec["rings"][0]
    assert (ring["layers"], ring["layers_planned"], ring["slid"]) == (2, 1, 1.0)
    monkeypatch.setattr(rg, "RING_RELAYER", False)
    _uv, _q, rec = rg.mesh(rect, [hole], 6.0, high=4.0)
    assert rec["rings"][0]["layers"] == 1 and "layers_planned" not in rec["rings"][0]


def test_the_tallest_layer_of_a_sweep_is_read_from_its_slabs():
    """PLAN-hex29: the layout counts a ring's cells long against the tallest layer the section is swept in."""
    from types import SimpleNamespace as NS

    from meshpipeline.engines import plate_sweep as ps

    pr = NS(slabs=[NS(lo=0.0, hi=8.0, prismatic=True), NS(lo=8.0, hi=12.0, prismatic=True)], occupied=None)
    assert ps._tallest(pr, 6.0) == pytest.approx(8.0) and ps._tallest(pr, 3.5) == pytest.approx(4.0)
    assert ps._tallest(NS(slabs=None, occupied=None), 6.0) == 0.0


@pytest.mark.parametrize(("name", "size"), [("plain", 4.0), ("plain", 6.0), ("counterbored", 4.0), ("counterbored", 6.0)])
def test_a_plate_with_a_hole_near_each_corner_is_hexahedra_at_the_size_set(tmp_path, name, size):
    """PLAN-hex29 through the builder. Plain holes 4 mm from two edges: wedges and 9 to 20 elements past a limit
    before. Counterbored ones: tetrahedra or half the size set before."""
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from tests.fea_fixtures import _box, _cut, _cyl

    s = _box(0, 0, 0, 120, 80, 12)
    if name == "plain":
        for x, y in ((9, 9), (111, 9), (9, 69), (109, 72)):
            s = _cut(s, _cyl(x, y, 0, 5.0, 12.0))
    else:
        for x, y in ((12, 12), (108, 12), (12, 68), (108, 68)):
            s = _cut(_cut(s, _cyl(x, y, 0, 4.0, 12.0)), _cyl(x, y, 8, 8.0, 4.0))
    b, sq = _build(tmp_path, s, size)
    assert b["mesh"] == "swept hexahedra" and b["penta"] == 0 and b["hex_share"] == 1.0
    assert b["size_mm"] == pytest.approx(size) and "size_fitted" not in b
    assert abs(b["mesh_volume_mm3"] / b["cad_volume_mm3"] - 1.0) < 6e-3
    assert sq["invalid"] == 0 and sq["past_any"] == 0

