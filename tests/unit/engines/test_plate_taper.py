# Responsibility: Pin PLAN-hex13 (a round face with a hole in its middle - a counterbore's floor - is rings of quads,
# and two holes near each other share the room between them) and PLAN-hex14 (a countersunk hole is bricks: its cone
# squared into a step, the step's nodes moved onto the cone) and PLAN-hex15 (a chamfered edge is bricks the same way; a
# step line near an edge is a narrow row; the rows behind a step follow it). Generated shapes only.
# Boundaries: the layout (engines/plate_ring_grid) and the node move (engines/plate_taper.move_onto) are pure; the
# builds run the product's own model builder.
from __future__ import annotations

import math

import numpy as np
import pytest

from meshpipeline.engines import plate_ring_grid as rg

HEX = {"bodies": {"Part_1": {"treatment": "solid_hex"}}}
FOUR = ((25.0, 20.0), (95.0, 20.0), (25.0, 60.0), (95.0, 60.0))


def _edges(uv, q):
    return np.linalg.norm(uv[q] - np.roll(uv[q], 1, axis=1), axis=2)


def _area(uv, q):
    p = uv[q]
    return 0.5 * ((p[:, 2, 0] - p[:, 0, 0]) * (p[:, 3, 1] - p[:, 1, 1]) - (p[:, 3, 0] - p[:, 1, 0]) * (p[:, 2, 1] - p[:, 0, 1]))


@pytest.mark.parametrize(("size", "r", "bore"), [(4.0, 8.0, 4.0), (2.0, 8.0, 4.0), (3.0, 6.0, 4.0), (4.0, 10.0, 3.0)])
def test_a_round_face_with_a_hole_in_its_middle_is_rings(size, r, bore):
    """PLAN-hex13: a counterbore's floor. Before, two circles on one centre were no layout and the whole section
    fell to free quads (quad corners 33 - 158 degrees on a plate with four of them)."""
    uv, q, rec = rg.mesh((0.0, 120.0, 0.0, 80.0), [rg.Circle(x, y, r, True, bore) for x, y in FOUR], size)
    ring = rec["rings"][0]
    assert ring["bore"]["radius"] == bore and ring["bore"]["layers"] >= 1
    assert rg.corner_min(uv, q) >= rg.MIN_CORNER
    away = np.linalg.norm(uv - np.array(FOUR[0]), axis=1)
    assert int((np.abs(away - bore) < 1e-9).sum()) == ring["cells_round"]      # (a whole circle of nodes on the hole)
    assert away.min() > bore - 1e-9                                             # (nothing inside the hole)
    area = float(np.abs(_area(uv, q)).sum())
    assert abs(area - (120.0 * 80.0 - 4 * math.pi * bore ** 2)) < 0.02 * 120.0 * 80.0
    # every cell between the two circles is no longer across than BORE_LONG of its side on the hole (+ a hair)
    mid = uv[q].mean(axis=1)
    between = np.linalg.norm(mid - np.array(FOUR[0]), axis=1) < r
    e = _edges(uv, q)[between]
    assert float((e.max(axis=1) / e.min(axis=1)).max()) <= rg.BORE_LONG * 1.6


def test_two_holes_near_each_other_share_the_room_between_them():
    """PLAN-hex13: two 16 mm round faces 4 mm apart at 2 mm. Before, both rings kept their full width and the row
    between them was 0.08 mm wide (a brick 26 times as long as wide)."""
    uv, q, rec = rg.mesh((0.0, 120.0, 0.0, 80.0), [rg.Circle(50.0, 40.0, 8.0, True, 4.0),
                                                    rg.Circle(70.0, 40.0, 8.0, True, 4.0)], 2.0)
    e = _edges(uv, q)
    assert float(e.min()) > 0.2 * 2.0
    assert float((e.max(axis=1) / e.min(axis=1)).max()) < 5.0
    assert all(r["width"][0] >= rg.RING_FLOOR * 2.0 - 1e-9 for r in rec["rings"])


def test_two_holes_with_no_room_for_a_row_between_them_are_no_layout():
    with pytest.raises(rg.NoLayout):
        rg.mesh((0.0, 120.0, 0.0, 80.0), [rg.Circle(50.0, 40.0, 8.0), rg.Circle(68.0, 40.0, 8.0)], 4.0)


def test_holes_well_apart_keep_their_rings_as_they_were():
    assert rg._beside([rg.Circle(20.0, 20.0, 5.0), rg.Circle(80.0, 20.0, 5.0)], 2.0) == [math.inf, math.inf]


def test_the_steps_nodes_go_onto_the_cone_in_their_own_order_and_no_other_node_moves():
    """PLAN-hex14, the move alone: floor (radius 4 - 8 at height 8) then wall (radius 8, height 8 - 12) laid along
    the cone's line from (4, 8) to (8, 12)."""
    from meshpipeline.engines import plate_taper as pt

    t = pt.Taper(at=np.array([10.0, 20.0, 0.0]), axis=np.array([0.0, 0.0, 1.0]), z_narrow=8.0, r_narrow=4.0,
                 z_wide=12.0, r_wide=8.0)
    rz = [(4.0, 8.0), (6.0, 8.0), (8.0, 8.0), (8.0, 10.0), (8.0, 12.0),          # the step, in order
          (12.0, 8.0), (8.0, 4.0), (4.0, 4.0), (12.0, 12.0)]                     # others
    for angle in (0.0, 1.1, 4.0):
        xyz = np.array([[10.0 + r * math.cos(angle), 20.0 + r * math.sin(angle), z] for r, z in rz])
        out, recs = pt.move_onto(xyz, [t], 1e-6)
        assert recs[0]["floor_nodes"] == 3 and recs[0]["wall_nodes"] == 2
        rho = np.linalg.norm(out[:, :2] - np.array([10.0, 20.0]), axis=1)
        assert np.allclose(np.c_[rho[:5], out[:5, 2]], [(4, 8), (5, 9), (6, 10), (7, 11), (8, 12)], atol=1e-9)
        assert np.allclose(out[5:], xyz[5:])
        assert np.allclose(np.arctan2(out[:, 1] - 20.0, out[:, 0] - 10.0), np.arctan2(xyz[:, 1] - 20.0, xyz[:, 0] - 10.0))


# ------------------------------------------------------------------------------------------- shapes (OpenCASCADE)

def _cone(x, y, z, r1, r2, h, axis=(0, 0, 1)):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCone
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    return BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(x, y, z), gp_Dir(*axis)), r1, r2, h).Shape()


def _sunk(at=FOUR, r_lo=4.0, r_hi=8.0, depth=4.0, thick=12.0, bottom=False):
    from tests.fea_fixtures import _box, _cut, _cyl

    s = _box(0, 0, 0, 120, 80, thick)
    for x, y in at:
        s = _cut(s, _cyl(x, y, 0, r_lo, thick))
        s = _cut(s, _cone(x, y, 0, r_hi, r_lo, depth) if bottom else _cone(x, y, thick - depth, r_lo, r_hi, depth))
    return s


def _solid(shape):
    from meshpipeline.engines import plate_prism as pp

    return pp.solids_of(shape)[0]


def test_a_countersink_is_read_as_a_taper_and_a_cone_that_is_no_hole_is_not():
    pytest.importorskip("OCP")
    from tests.fea_fixtures import _box, _cut, _cyl, _fuse

    from meshpipeline.engines import plate_prism as pp
    from meshpipeline.engines import plate_taper as pt

    got = pt.tapers_of(_solid(_sunk()))
    assert len(got) == 4
    assert sorted({(round(t.r_narrow, 6), round(t.r_wide, 6), round(t.z_narrow, 6), round(t.z_wide, 6)) for t in got}) \
        == [(4.0, 8.0, 8.0, 12.0)]
    low = pt.tapers_of(_solid(_sunk(bottom=True)))
    assert {(round(t.z_narrow, 6), round(t.z_wide, 6)) for t in low} == {(4.0, 0.0)}
    plain = _box(0, 0, 0, 120, 80, 12)
    for x, y in FOUR:
        plain = _cut(plain, _cyl(x, y, 0, 4.0, 12.0))
    assert pt.tapers_of(_solid(plain)) == [] and pt.squared(_solid(plain)) is None
    # a cone-shaped BOSS (material inside the cone) and a drill point (the cone runs to a point) are no tapered holes
    boss = _fuse(_box(0, 0, 0, 60, 60, 10), _cone(30, 30, 10, 10.0, 6.0, 8.0))
    assert pt.tapers_of(_solid(boss)) == []
    point = _cut(_cut(_box(0, 0, 0, 60, 60, 20), _cyl(30, 30, 8, 5.0, 12.0)), _cone(30, 30, 5, 0.0, 5.0, 3.0))
    assert pt.tapers_of(_solid(point)) == []
    # squared: each cone a step of its wide radius over its own height, one solid, a prism stack
    solid = _solid(_sunk())
    sq, tapers = pt.squared(solid)
    ring = math.pi * (8.0 ** 2 - (8.0 ** 2 + 8.0 * 4.0 + 4.0 ** 2) / 3.0) * 4.0     # cylinder less the cone's frustum
    assert abs((pp.volume(solid) - pp.volume(sq)) - 4 * ring) < 1e-3 * 4 * ring
    assert len(tapers) == 4 and pt.tapers_of(sq) == [] and pp.read(sq).sweepable


def _build(shape, tmp_path, size):
    from meshpipeline.engines import model_build as mb

    m, rec = mb.build(None, tmp_path, solids=[_solid(shape)], spec_raw=HEX, whole_size_mm=size, hand_over=True)
    kinds: dict[str, int] = {}
    for b in m.blocks:
        kinds[b.kind] = kinds.get(b.kind, 0) + len(b.conn)
    return m, rec["bodies"]["Part_1"], kinds


@pytest.mark.parametrize(("name", "kw", "size"), [
    ("countersunk plate, 4 mm", {}, 4.0),
    ("countersunk plate, 3 mm", {}, 3.0),
    ("countersunk from below", {"bottom": True}, 4.0),
    ("steep (60 degree) countersink", {"r_hi": 6.0, "depth": 3.4641}, 4.0),
    ("a 1 mm chamfer on the hole's mouth", {"r_lo": 5.0, "r_hi": 6.0, "depth": 1.0}, 4.0),
    ("thin plate, the cone most of its thickness", {"r_lo": 3.0, "r_hi": 6.0, "depth": 3.0, "thick": 5.0}, 4.0),
])
def test_a_countersunk_plate_is_all_bricks_on_its_cones(tmp_path, name, kw, size):
    """PLAN-hex14: before, one cone put the whole plate on bricks-and-tetrahedra (1,545 bricks, 2,762 tetrahedra and
    168 pyramids at 4 mm, 181 tetrahedra under 0.2). Now all bricks; the mesh is the body with its cones, not the
    squared one: the volume, and where the nodes of each hole lie."""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from meshpipeline.engines import solid_shape as ss

    kw = {"r_lo": 4.0, "r_hi": 8.0, "depth": 4.0, "thick": 12.0, "bottom": False, **kw}
    m, r, kinds = _build(_sunk(**kw), tmp_path, size)
    assert set(kinds) == {"CHEXA"}, (name, kinds, r.get("tapered_holes"))
    assert r["mesh"] == "swept hexahedra" and r["tapered_holes"]["kept"] and r["tapered_holes"]["holes"] == 4
    assert abs(r["mesh_volume_mm3"] - r["cad_volume_mm3"]) < 2e-3 * r["cad_volume_mm3"], name
    x = np.asarray(m.nodes, float)
    z_n = kw["depth"] if kw["bottom"] else kw["thick"] - kw["depth"]
    z_w = 0.0 if kw["bottom"] else kw["thick"]
    for cx, cy in FOUR:
        rho = np.linalg.norm(x[:, :2] - np.array([cx, cy]), axis=1)
        share = np.clip((x[:, 2] - z_n) / (z_w - z_n), 0.0, 1.0)
        wall = kw["r_lo"] + share * (kw["r_hi"] - kw["r_lo"])          # the hole's own radius at each node's height
        assert float((rho - wall).min()) > -1e-6, name                 # (no node inside the hole or its cone)
        on = (np.abs(rho - wall) < 1e-6) & (share > 1e-6) & (share < 1.0 - 1e-6)
        assert int(on.sum()) >= 8, name                                # (a circle of nodes ON the cone, between its ends)
    sq = ss.measure(m)
    assert sq["invalid"] == 0 and sq["figures"]["scaled_jacobian_brick"]["worst"] > 0.4, name


def test_countersunk_holes_near_an_edge_are_built_a_step_finer_and_say_so(tmp_path):
    """PLAN-hex14 with PLAN-hex11: holes whose cones leave 4 mm of plate at the edge and between two of them. At 4 mm
    their rings do not fit; before, the part had no brick mesh at all (the bricks-and-tetrahedra mesh raised)."""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from meshpipeline.engines import solid_shape as ss

    m, r, kinds = _build(_sunk(at=((12.0, 12.0), (12.0, 40.0), (40.0, 12.0), (60.0, 40.0), (80.0, 40.0))), tmp_path, 4.0)
    assert set(kinds) == {"CHEXA"}, (kinds, r.get("tapered_holes"))
    fit = r["size_fitted"]
    assert fit["asked_mm"] == 4.0 and fit["built_mm"] < 4.0 and r["size_mm"] == fit["built_mm"]
    assert abs(r["mesh_volume_mm3"] - r["cad_volume_mm3"]) < 2e-3 * r["cad_volume_mm3"]
    sq = ss.measure(m)["figures"]
    assert sq["aspect"]["worst"] < 6.0 and sq["scaled_jacobian_brick"]["worst"] > 0.4


def test_a_countersunk_plate_built_again_in_the_same_folder_is_the_same_mesh(tmp_path):
    """The section made earlier is reused (plate_sweep keeps it): a reused section is still our rows and rings, so
    the second build is not sent a step finer. (Lab, 12 Dec: 1,970 bricks, then 2,976 in the same folder.)"""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    _m, first, kinds1 = _build(_sunk(), tmp_path, 4.0)
    _m, again, kinds2 = _build(_sunk(), tmp_path, 4.0)
    assert kinds1 == kinds2 and "size_fitted" not in first and "size_fitted" not in again
    assert again["tapered_holes"]["kept"] and again["size_mm"] == 4.0


def test_a_part_with_no_tapered_hole_is_built_as_before(tmp_path):
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from tests.fea_fixtures import _box, _cut, _cyl

    s = _box(0, 0, 0, 120, 80, 12)
    for x, y in FOUR:
        s = _cut(s, _cyl(x, y, 0, 4.0, 12.0))
    _m, r, kinds = _build(s, tmp_path, 4.0)
    assert set(kinds) == {"CHEXA"} and "tapered_holes" not in r and "size_fitted" not in r and r["size_mm"] == 4.0



# ---- PLAN-hex15: chamfered edges -------------------------------------------------------------------------------------

def _chamfered(d, pick, box=(100.0, 60.0, 24.0), holes=((25.0, 30.0), (75.0, 30.0)), r=6.0):
    """A drilled block with the edges `pick(a, b)` says (by their two end points) chamfered `d` mm."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeChamfer
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from tests.fea_fixtures import _box, _cut, _cyl

    s = _box(0, 0, 0, *box)
    mk, seen, ex = BRepFilletAPI_MakeChamfer(s), [], TopExp_Explorer(s, TopAbs_EDGE)
    while ex.More():
        e = TopoDS.Edge_s(ex.Current())
        ex.Next()
        if any(e.IsSame(o) for o in seen):
            continue
        seen.append(e)
        c = BRepAdaptor_Curve(e)
        a, b = c.Value(c.FirstParameter()), c.Value(c.LastParameter())
        if pick((a.X(), a.Y(), a.Z()), (b.X(), b.Y(), b.Z())):
            mk.Add(d, e)
    s = mk.Shape()
    for x, y in holes:
        s = _cut(s, _cyl(x, y, 0, r, box[2]))
    return s


def _top(h):
    return lambda a, b: abs(a[2] - h) < 1e-6 and abs(b[2] - h) < 1e-6


def _flat_ends(a, b):
    return abs(a[2] - b[2]) < 1e-6                                   # every edge of the top and of the bottom face


def _upright(a, b):
    return abs(a[0] - b[0]) < 1e-6 and abs(a[1] - b[1]) < 1e-6


def _rib_bracket():
    """An L-bracket with a triangular rib in its corner: the rib's slanted face is NO chamfer (it stops part-way)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.gp import gp_Pnt, gp_Vec
    from tests.fea_fixtures import _box, _fuse

    poly = BRepBuilderAPI_MakePolygon(gp_Pnt(10, 26, 10), gp_Pnt(50, 26, 10), gp_Pnt(10, 26, 50), True).Wire()
    rib = BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(poly).Face(), gp_Vec(0, 8, 0)).Shape()
    return _fuse(_fuse(_box(0, 0, 0, 80, 60, 10), _box(0, 0, 10, 10, 60, 50)), rib)


def test_a_chamfer_is_read_and_a_rib_or_a_face_between_two_chamfers_is_not():
    pytest.importorskip("OCP")
    from meshpipeline.engines import plate_taper as pt

    one = pt.ramps_of(_solid(_chamfered(4.0, lambda a, b: _top(24.0)(a, b) and abs(a[1]) < 1e-6 and abs(b[1]) < 1e-6)))
    assert len(one) == 1
    r = one[0]
    assert abs(r.floor - 4.0) < 1e-6 and abs(r.wall - 4.0) < 1e-6 and abs(r.run[1] - r.run[0] - 100.0) < 1e-6
    # top AND bottom edges chamfered: 8 chamfers - the 4 side faces between them read as chamfers too, and are none
    assert len(pt.ramps_of(_solid(_chamfered(2.0, _flat_ends, box=(100.0, 60.0, 12.0))))) == 8
    assert len(pt.ramps_of(_solid(_chamfered(6.0, _upright)))) == 4
    assert pt.ramps_of(_solid(_rib_bracket())) == []
    # squared, no chamfer is left and the body is a stepped prism
    from meshpipeline.engines import plate_prism as pp

    sq = pt.squared(_solid(_chamfered(4.0, _top(24.0))))
    assert sq is not None and len(sq[1]) == 4 and pp.read(sq[0]).sweepable


@pytest.mark.parametrize(("name", "d", "pick", "box", "size", "edges"), [
    ("all four top edges, 4 mm", 4.0, _top(24.0), (100.0, 60.0, 24.0), 4.0, 4),
    ("one top edge", 4.0, lambda a, b: _top(24.0)(a, b) and abs(a[1]) < 1e-6 and abs(b[1]) < 1e-6, (100.0, 60.0, 24.0), 4.0, 1),
    ("top and bottom edges, 2 mm on a 12 mm plate", 2.0, _flat_ends, (100.0, 60.0, 12.0), 4.0, 8),
    ("a 1 mm chamfer at 4 mm: a narrow row", 1.0, _top(24.0), (100.0, 60.0, 24.0), 4.0, 4),
    ("four upright edges, 6 mm, at 2 mm", 6.0, _upright, (100.0, 60.0, 24.0), 2.0, 4),
])
def test_a_chamfered_block_is_all_bricks_on_its_chamfers(tmp_path, name, d, pick, box, size, edges):
    """PLAN-hex15: before, one chamfered edge put the whole block on bricks-and-tetrahedra (all four top edges at
    4 mm: 1,806 bricks, 5,410 tetrahedra, 504 pyramids, 55 tetrahedra under 0.2). Now all bricks in rows, and the mesh
    is the chamfered body, not the squared one: its volume, and every surface node on one of the body's own faces."""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer

    from meshpipeline.engines import solid_shape as ss

    shape = _chamfered(d, pick, box=box)
    m, r, kinds = _build(shape, tmp_path, size)
    th = r.get("tapered_holes") or {}
    assert set(kinds) == {"CHEXA"}, (name, kinds, th)
    assert th.get("kept") and th["edges"] == edges and th["holes"] == 0, (name, th)
    assert "laid out directly" in " ".join(r.get("flat_notes") or []), name            # rows and rings, not free quads
    assert r.get("size_mm") == size and "size_fitted" not in r, name
    assert abs(r["mesh_volume_mm3"] - r["cad_volume_mm3"]) < 2e-3 * r["cad_volume_mm3"], name
    x = np.asarray(m.nodes, float)
    hexa = np.vstack([np.asarray(b.conn, int) - 1 for b in m.blocks])
    every = np.vstack([hexa[:, list(fc)] for fc in ((0, 1, 2, 3), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6),
                                                    (3, 0, 4, 7))])
    _u, first, count = np.unique(np.sort(every, axis=1), axis=0, return_index=True, return_counts=True)
    skin = np.unique(every[first[count == 1]])
    shell = TopExp_Explorer(_solid(shape), TopAbs_SHELL).Current()
    off = max(BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*[float(v) for v in x[n]])).Vertex(),
                                         shell).Value() for n in skin[:: max(1, len(skin) // 600)])
    assert off < 1e-5, (name, off)                                   # (no surface node off the body's own faces)
    sq = ss.measure(m)
    assert sq["invalid"] == 0 and sq["figures"]["scaled_jacobian_brick"]["worst"] > 0.45, name
    if name.startswith("four upright"):
        # the rows behind each chamfer follow it: before that, the first row took the whole move (28.7 degrees)
        assert th["rows_follow"] > 0.0 and sq["figures"]["min_angle_quad"]["worst"] >= 45.0, (name, th)


def test_beside_a_corner_where_two_chamfers_meet_the_rows_still_follow(tmp_path):
    """PLAN-hex15: at the corner the step's nodes are shared by both chamfers and the rows behind take no move; their
    share rises evenly over one reach along the edge. (Before: a steep rise twisted 400 faces past 10 degrees and the
    rows were left where they were: 144 of 16,296 bricks at 36.9 degrees on this block at 2 mm; now 42.)"""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from meshpipeline.engines import solid_shape as ss

    m, r, kinds = _build(_chamfered(4.0, _top(24.0)), tmp_path, 2.0)
    th = r["tapered_holes"]
    assert set(kinds) == {"CHEXA"} and th["kept"] and th["edges"] == 4
    past = th["rows_follow_past"]
    assert th["rows_follow"] > 0.0 and min(past[1:]) < 0.6 * past[0], th
    sq = ss.measure(m)["figures"]
    assert sq["min_angle_quad"]["past"] <= 60 and sq["warp_deg"]["past"] <= 60, sq


def test_a_chamfered_and_countersunk_plate_is_all_bricks(tmp_path):
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from tests.fea_fixtures import _cut, _cyl

    s = _chamfered(3.0, _top(12.0), box=(120.0, 80.0, 12.0), holes=())
    for x, y in FOUR:
        s = _cut(_cut(s, _cyl(x, y, 0, 4.0, 12.0)), _cone(x, y, 8.0, 4.0, 8.0, 4.0))
    _m, r, kinds = _build(s, tmp_path, 4.0)
    th = r["tapered_holes"]
    assert set(kinds) == {"CHEXA"} and th["kept"] and th["holes"] == 4 and th["edges"] == 4, (kinds, th)
    assert abs(r["mesh_volume_mm3"] - r["cad_volume_mm3"]) < 2e-3 * r["cad_volume_mm3"]


def test_a_body_that_is_a_prism_as_it_stands_is_never_squared_into_free_quads(tmp_path):
    """Upright chamfers leave the block a prism: it is squared only when the squared section lays in rows."""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    _m, r, kinds = _build(_chamfered(6.0, _upright), tmp_path, 4.0)
    assert set(kinds) == {"CHEXA"}
    th = r.get("tapered_holes") or {}
    assert not th.get("kept") or "laid out directly" in " ".join(r.get("flat_notes") or [])


# ---- PLAN-hex17: fillets in inner corners ----------------------------------------------------------------------------

def _rounded(shape, r, pick):
    """`shape` with the edges `pick(a, b)` says (by their two end points) rounded `r` mm."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    mk, seen, ex = BRepFilletAPI_MakeFillet(shape), [], TopExp_Explorer(shape, TopAbs_EDGE)
    while ex.More():
        e = TopoDS.Edge_s(ex.Current())
        ex.Next()
        if any(e.IsSame(s) for s in seen):
            continue
        seen.append(e)
        c = BRepAdaptor_Curve(e)
        a, b = c.Value(c.FirstParameter()), c.Value(c.LastParameter())
        if pick((a.X(), a.Y(), a.Z()), (b.X(), b.Y(), b.Z())):
            mk.Add(r, e)
    return mk.Shape()


def _foot(x):
    """The edge along y at height 10 and this x (the foot of an upright wall on a 10 mm base)."""
    return lambda a, b: all(abs(p[0] - x) < 1e-6 and abs(p[2] - 10.0) < 1e-6 for p in (a, b))


def _filleted_bracket(r, holes=True):
    """An L-bracket (80 x 50, 10 mm legs, 60 high) with a fillet of radius r in its inside corner."""
    from tests.fea_fixtures import _box, _cut, _cyl, _fuse

    s = _rounded(_fuse(_box(0, 0, 0, 80, 50, 10), _box(0, 0, 10, 10, 50, 50)), r, _foot(10.0))
    for y in ((15.0, 35.0) if holes else ()):
        s = _cut(s, _cyl(50, y, 0, 4.0, 10.0))
    return s


def test_a_fillet_in_an_inner_corner_is_read_and_a_rounded_outer_edge_is_not():
    pytest.importorskip("OCP")
    from tests.fea_fixtures import _box

    from meshpipeline.engines import plate_taper as pt

    got = pt.fillets_of(_solid(_filleted_bracket(6.0)))
    assert len(got) == 1 and got[0].arc
    f = got[0]
    assert f.floor == pytest.approx(6.0) and f.wall == pytest.approx(6.0) and f.run[1] - f.run[0] == pytest.approx(50.0)
    assert sorted((round(f.up_lo, 6), round(f.out_lo, 6))) == [10.0, 10.0]           # the sharp corner it fills
    assert pt.ramps_of(_solid(_filleted_bracket(6.0))) == []
    # an outer edge rounded: the open space is not on the round face's axis side
    block = _rounded(_box(0, 0, 0, 60, 40, 20), 5.0, lambda a, b: all(abs(p[0]) < 1e-6 and abs(p[2] - 20) < 1e-6 for p in (a, b)))
    assert pt.fillets_of(_solid(block)) == []
    # squared, the corner is sharp again and nothing is left to square
    sq = pt.squared(_solid(_filleted_bracket(6.0)))
    assert sq is not None and len(sq[1]) == 1 and pt.fillets_of(sq[0]) == []


def test_the_corners_nodes_go_round_the_fillet_in_their_own_order():
    """PLAN-hex17, the move alone: floor then wall of a corner at (up 10, out 10), radius 6, laid round the quarter
    circle centred at (16, 16). Its two ends stay where they are (the round face is tangent there)."""
    from meshpipeline.engines import plate_taper as pt

    f = pt.Ramp(up=np.array([0.0, 0, 1]), out=np.array([1.0, 0, 0]), along=np.array([0.0, 1, 0]), up_lo=10.0,
                up_hi=16.0, out_lo=10.0, out_hi=16.0, run=(0.0, 50.0), arc=True)
    floor = [[x, 5.0, 10.0] for x in (16.0, 14.0, 12.0, 10.0)]                       # from its outer edge to the corner
    wall = [[10.0, 5.0, z] for z in (12.0, 14.0, 16.0)]
    other = [[30.0, 5.0, 10.0], [10.0, 5.0, 30.0], [5.0, 5.0, 5.0]]
    xyz = np.array(floor + wall + other)
    out, recs = pt.move_onto(xyz, [f], 1e-6)
    centre = np.array([16.0, 5.0, 16.0])
    assert np.linalg.norm(out[:7] - centre, axis=1) == pytest.approx(6.0)             # all on the round face
    assert np.array_equal(out[0], xyz[0]) and out[6] == pytest.approx(xyz[6])          # its two ends stay
    turn = np.degrees(np.arctan2(centre[0] - out[:7, 0], centre[2] - out[:7, 2]))
    assert turn == pytest.approx(np.arange(7) * 15.0, abs=1e-6)                      # even steps, in their order
    assert np.array_equal(out[7:], xyz[7:])                                          # no other node moves
    assert recs[0]["floor_nodes"] == 4


@pytest.mark.parametrize(("name", "make", "size", "fillets"), [
    ("6 mm fillet, 4 mm", lambda: _filleted_bracket(6.0), 4.0, 1),
    ("6 mm fillet, 2 mm", lambda: _filleted_bracket(6.0), 2.0, 1),
    ("a fillet smaller than an element (2 mm at 4 mm)", lambda: _filleted_bracket(2.0), 4.0, 1),
    ("a wide fillet (16 mm at 4 mm)", lambda: _filleted_bracket(16.0), 4.0, 1),
    ("no holes: the fillet runs along the sweep", lambda: _filleted_bracket(6.0, holes=False), 4.0, 1),
])
def test_a_filleted_corner_is_all_hexahedra_on_its_round_face(tmp_path, name, make, size, fillets):
    """PLAN-hex17: before, one fillet put the whole bracket on hexahedra-and-tetrahedra (lab, 4 mm: 990 hexahedra,
    2,148 tetrahedra, 80 of them under 0.2). Now all hexahedra, and the mesh is the body with its fillet: the
    volume, and where the corner's nodes lie."""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from meshpipeline.engines import plate_prism as pp
    from meshpipeline.engines import plate_taper as pt
    from meshpipeline.engines import solid_shape as ss

    solid = _solid(make())
    f = pt.fillets_of(solid)[0]
    m, r, kinds = _build(solid, tmp_path, size)
    assert set(kinds) == {"CHEXA"}, (name, kinds, r.get("tapered_holes"))
    th = r["tapered_holes"]
    assert th["kept"] and th["fillets"] == fillets and th["edges"] == 0 and th["holes"] == 0
    sq = ss.measure(m)
    assert sq["invalid"] == 0 and sq["past_any"] == 0 and sq["figures"]["scaled_jacobian_brick"]["worst"] > 0.7, name
    assert abs(r["mesh_volume_mm3"] / pp.volume(solid) - 1.0) < 0.005
    # no node in the open space the round face looks into, and whole lines of nodes on it
    x = np.asarray(m.nodes, float)
    up, side = x @ f.up, x @ f.out
    away = np.hypot(up - f.up_hi, side - f.out_hi)
    boxed = (up < f.up_hi - 1e-6) & (side < f.out_hi - 1e-6)
    assert away[boxed].min() > f.floor - 1e-6
    assert int((np.abs(away[boxed] - f.floor) < 1e-6).sum()) >= 3


def test_a_wall_with_a_fillet_at_its_foot_on_both_sides_is_all_hexahedra(tmp_path):
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from tests.fea_fixtures import _box, _cut, _cyl, _fuse

    s = _fuse(_box(0, 0, 0, 100, 50, 10), _box(45, 0, 10, 10, 50, 40))
    s = _rounded(s, 5.0, lambda a, b: _foot(45.0)(a, b) or _foot(55.0)(a, b))
    for x in (20.0, 80.0):
        s = _cut(s, _cyl(x, 25, 0, 4.0, 10.0))
    _m, r, kinds = _build(s, tmp_path, 4.0)
    assert set(kinds) == {"CHEXA"} and r["tapered_holes"]["fillets"] == 2 and r["tapered_holes"]["kept"]
