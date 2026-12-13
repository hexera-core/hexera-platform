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


# ---- PLAN-hex18: mitred corners, chamfers smaller than an element, a value at its limit ------------------------------

def _grid(nx, ny, nz):
    """A block of unit hexahedra: (nodes, hexahedra in CHEXA order)."""
    ids = np.arange((nx + 1) * (ny + 1) * (nz + 1)).reshape(nx + 1, ny + 1, nz + 1)
    xyz = np.array([[i, j, k] for i in range(nx + 1) for j in range(ny + 1) for k in range(nz + 1)], float)
    hexa = [[ids[i, j, k], ids[i + 1, j, k], ids[i + 1, j + 1, k], ids[i, j + 1, k],
             ids[i, j, k + 1], ids[i + 1, j, k + 1], ids[i + 1, j + 1, k + 1], ids[i, j + 1, k + 1]]
            for i in range(nx) for j in range(ny) for k in range(nz)]
    return xyz, np.array(hexa, int)


def _two_steps():
    """The steps of two chamfers (1 x 1) along the x = 0 and the y = 0 top edges of a block whose floor is z = 2."""
    from meshpipeline.engines import plate_taper as pt

    z, x, y = np.array([0.0, 0, 1]), np.array([1.0, 0, 0]), np.array([0.0, 1, 0])
    return [pt.Ramp(up=z, out=-x, along=np.cross(z, -x), up_lo=2.0, up_hi=3.0, out_lo=-1.0, out_hi=0.0, run=(-3.0, 0.0)),
            pt.Ramp(up=-y, out=z, along=np.cross(-y, z), up_lo=-1.0, up_hi=0.0, out_lo=2.0, out_hi=3.0, run=(0.0, 3.0))]


def test_the_corner_two_steps_share_is_mitred_node_for_node():
    """PLAN-hex18, the mitre alone: the corner's column of hexahedra goes, the two sides it leaves are one, on the
    corner's diagonal. (The second chamfer is read with its two faces the other way round: only the order they were
    read in.)"""
    from meshpipeline.engines import plate_taper as pt

    xyz, hexa = _grid(3, 3, 2)
    out, hx, pn, got = pt.mitred(xyz, hexa, np.zeros((0, 6), int), _two_steps(), 1e-9)
    assert got == {"corners": 1, "left": 0} and len(hx) == len(hexa) - 2 and len(pn) == 0
    assert len(out) == len(xyz) - 2 * 3                              # (the corner's own line, and one of each pair)
    assert len(np.unique(hx)) == len(out)                            # no node left over
    # the two hexahedra beside the corner now meet on the diagonal: a node at the corner, none at (1, 0) or (0, 1)
    plan = {(round(float(p[0]), 9), round(float(p[1]), 9)) for p in out}
    assert (0.0, 0.0) in plan and (1.0, 0.0) not in plan and (0.0, 1.0) not in plan and (1.0, 1.0) in plan
    p = out[hx]
    vol = np.einsum("ij,ij->i", np.cross(p[:, 1] - p[:, 0], p[:, 3] - p[:, 0]), p[:, 4] - p[:, 0])
    assert (vol > 0.0).all()
    # a corner that is not the body's own all the way (another element on its outer face) is left as it was
    more = np.vstack([xyz, [[-1.0, 0, 0], [-1.0, 1, 0], [-1.0, 0, 1], [-1.0, 1, 1]]])
    n = len(xyz)
    ids = {tuple(int(v) for v in q): k for k, q in enumerate(xyz)}
    beside = [n, ids[(0, 0, 0)], ids[(0, 1, 0)], n + 1, n + 2, ids[(0, 0, 1)], ids[(0, 1, 1)], n + 3]
    _o, hx2, _p, got2 = pt.mitred(more, np.vstack([hexa, beside]), np.zeros((0, 6), int), _two_steps(), 1e-9)
    assert got2 == {"corners": 0, "left": 1} and len(hx2) == len(hexa) + 1


def test_a_hexahedron_folded_on_a_crease_is_two_wedges_and_so_is_the_one_behind_it():
    """PLAN-hex18: the top face of a column of two hexahedra is folded on one diagonal (the body's surface is flat
    up to the line x + y = 1 and slanted past it). Both become two wedges cut on that diagonal; a face that is only
    twisted (no diagonal lies on the surface) is left whole and counted."""
    from meshpipeline.engines import plate_taper as pt

    xyz, hexa = _grid(1, 1, 2)
    top = int(np.flatnonzero((xyz == [1.0, 1.0, 2.0]).all(axis=1))[0])
    xyz[top, 2] = 2.5

    def gap(p):
        return abs(float(p[2]) - (2.0 + 0.5 * max(0.0, float(p[0] + p[1]) - 1.0))) if p[2] > 1.5 else 0.0

    hx, pn, got = pt.split_creased(xyz, hexa, np.zeros((0, 6), int), gap)
    assert got == {"columns": 1, "wedges": 4, "left": 0} and len(hx) == 0 and len(pn) == 4
    p = xyz[pn]
    assert (np.einsum("ij,ij->i", np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), p[:, 3] - p[:, 0]) > 0.0).all()
    cut = {tuple(sorted((round(float(xyz[n][0])), round(float(xyz[n][1]))) for n in w[:3])) for w in pn}
    assert all((1, 0) in tri and (0, 1) in tri for tri in cut)       # every wedge has the crease as an edge
    hx, pn, got = pt.split_creased(xyz, hexa, np.zeros((0, 6), int), lambda p: 0.3)
    assert got == {"columns": 0, "wedges": 0, "left": 1} and len(hx) == 2 and len(pn) == 0


def test_where_two_chamfers_meet_an_element_edge_lies_on_the_line_between_them(tmp_path):
    """PLAN-hex18 (read on dev, 12 Dec: warp 60 on 20 elements of this block at 4 mm). Now the four corners are
    mitred: all hexahedra, no face folded 60 degrees, and nodes on each mitre line from its foot to its top."""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from meshpipeline.engines import solid_shape as ss

    m, r, kinds = _build(_chamfered(4.0, _top(24.0)), tmp_path, 4.0)
    th = r["tapered_holes"]
    assert set(kinds) == {"CHEXA"} and th["kept"] and th["mitres"] == {"corners": 4, "left": 0}, (kinds, th)
    sq = ss.measure(m)
    assert sq["invalid"] == 0 and sq["figures"]["warp_deg"]["worst"] < 30.0 and sq["figures"]["warp_deg"]["past"] <= 8
    assert th["past_a_limit"] <= 8
    x = np.asarray(m.nodes, float)
    on = (np.abs(x[:, 0] - x[:, 1]) < 1e-6) & (x[:, 0] <= 4.0 + 1e-6) & (np.abs(x[:, 2] - 20.0 - x[:, 0]) < 1e-6)
    assert int(on.sum()) >= 3 and x[on][:, 0].min() < 1e-6 and x[on][:, 0].max() > 4.0 - 1e-6
    assert abs(r["mesh_volume_mm3"] - r["cad_volume_mm3"]) < 2e-3 * r["cad_volume_mm3"]


def test_a_chamfer_smaller_than_an_element_is_one_line_of_nodes(tmp_path):
    """PLAN-hex18 (read on dev: edge ratio 8.78 on 172 elements of this block, a 1 mm chamfer at 4 mm). Squared into
    a step it is a column 0.5 mm wide. Filled instead, the edge's own line of nodes carries it: nothing past a limit,
    every node of the body's skin still on the body."""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer

    from meshpipeline.engines import plate_prism as pp
    from meshpipeline.engines import plate_taper as pt
    from meshpipeline.engines import solid_shape as ss

    shape = _chamfered(1.0, _top(24.0))
    sq = pt.squared(_solid(shape), 4.0)
    assert sq is not None and all(r.fill for r in sq[1]) and pp.volume(sq[0]) > pp.volume(_solid(shape))
    assert not any(r.fill for r in pt.squared(_solid(shape), 2.0)[1])          # at 2 mm it has a row of its own
    m, r, kinds = _build(shape, tmp_path, 4.0)
    th = r["tapered_holes"]
    assert th["kept"] and th["small_edges"] == 4 and th["past_a_limit"] == 0, th
    assert set(kinds) <= {"CHEXA", "CPENTA"} and kinds.get("CPENTA", 0) <= 0.05 * kinds["CHEXA"], kinds
    got = ss.measure(m)
    assert got["invalid"] == 0 and got["past_any"] == 0 and got["figures"]["aspect"]["worst"] < 3.0
    assert abs(r["mesh_volume_mm3"] - r["cad_volume_mm3"]) < 5e-3 * r["cad_volume_mm3"]
    x = np.asarray(m.nodes, float)
    shell = TopExp_Explorer(_solid(shape), TopAbs_SHELL).Current()
    edge = np.flatnonzero((x[:, 2] > 23.0) & ((x[:, 0] < 1.0) | (x[:, 1] < 1.0)))
    assert len(edge) and max(BRepExtrema_DistShapeShape(
        BRepBuilderAPI_MakeVertex(gp_Pnt(*[float(v) for v in x[n]])).Vertex(), shell).Value() for n in edge) < 1e-5
    assert any("smaller than an element" in n for n in r.get("sweep_notes") or [])


def test_a_value_at_its_limit_is_not_past_it():
    from meshpipeline.engines import solid_shape as ss

    assert ss._past(np.array([135.0000001, 135.01, 120.0]), "<=", 135.0).tolist() == [False, True, False]
    assert ss._past(np.array([44.9999999, 44.9, 60.0]), ">=", 45.0).tolist() == [False, True, False]


# ---- PLAN-hex19: two features' levels a fraction of an element apart are one layer line -----------------------------
def _chamfered_and_sunk():
    """A 120 x 80 x 12 plate: its four top edges chamfered 3 mm (lower edge at 9 mm), four through holes countersunk
    4 mm deep (narrow end at 8 mm)."""
    from tests.fea_fixtures import _cut, _cyl

    s = _chamfered(3.0, _top(12.0), box=(120.0, 80.0, 12.0), holes=())
    for x, y in FOUR:
        s = _cut(_cut(s, _cyl(x, y, 0, 4.0, 12.0)), _cone(x, y, 8.0, 4.0, 8.0, 4.0))
    return s


def test_a_chamfers_step_is_cut_on_the_level_a_countersink_beside_it_has():
    """At 4 mm the chamfer's lower edge and the countersink's narrow end are a quarter of an element apart: each
    chamfer's step is cut to 8 mm and knows its edge is 1 mm above. The chamfer's own line is unchanged. At 1 mm the
    two are a whole element apart and nothing is changed."""
    pytest.importorskip("OCP")
    from meshpipeline.engines import plate_taper as pt

    solid = _solid(_chamfered_and_sunk())
    ramps = [f for f in pt.squared(solid, 4.0)[1] if isinstance(f, pt.Ramp)]
    assert len(ramps) == 4
    for r in ramps:
        # (which of a chamfer's two faces is `up` is only the order they were read in)
        assert sorted((round(r.lift, 6), round(r.inset, 6))) == [0.0, 1.0], (r.lift, r.inset)
        a0, t0 = pt._onto(r, 0.0)
        a1, t1 = pt._onto(r, r.floor + r.wall)
        ends = [r.point(r.up_lo + float(a), r.out_hi - float(t), 0.0) for a, t in ((a0, t0), (a1, t1))]
        assert sorted(round(float(p[2]), 6) for p in ends) == [9.0, 12.0], ends
    assert not any(f.lift or f.inset for f in pt.squared(solid, 1.0)[1] if isinstance(f, pt.Ramp))


def test_a_step_is_not_cut_deeper_than_the_material_under_it():
    """A 3 mm chamfer on the top edges of a plate 4 mm thick, at 4 mm: the bottom face is 1 mm under the chamfer's
    lower edge, but a step cut down to it would be a cut right through - the step stays where the chamfer ends."""
    pytest.importorskip("OCP")
    from meshpipeline.engines import plate_taper as pt

    got = pt.squared(_solid(_chamfered(3.0, _top(4.0), box=(100.0, 60.0, 4.0), holes=())), 4.0)
    assert got is not None and len(got[1]) == 4 and not any(r.lift or r.inset for r in got[1])


def test_between_a_chamfer_and_a_countersink_a_millimetre_apart_there_is_no_thin_layer(tmp_path):
    """Read on dev (12 Dec): edge ratio 8.4 on 194 elements of this plate at 4 mm, a 1 mm layer between the two
    features' levels. Now one layer line serves both: all hexahedra, no edge ratio past its limit, every node of the
    skin on the body, and the notes say so."""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer

    from meshpipeline.engines import solid_shape as ss

    shape = _chamfered_and_sunk()
    m, r, kinds = _build(shape, tmp_path, 4.0)
    th = r["tapered_holes"]
    assert set(kinds) == {"CHEXA"} and th["kept"] and th["on_a_level"] == 4 and th["holes"] == 4, (kinds, th)
    got = ss.measure(m)
    assert got["invalid"] == 0 and got["figures"]["aspect"]["past"] == 0 and got["figures"]["aspect"]["worst"] < 5.0
    assert th["past_a_limit"] <= 16
    assert abs(r["mesh_volume_mm3"] - r["cad_volume_mm3"]) < 2e-3 * r["cad_volume_mm3"]
    x = np.asarray(m.nodes, float)
    shell = TopExp_Explorer(_solid(shape), TopAbs_SHELL).Current()
    # the nodes of the two side faces above 7.5 mm and of the top face's first 3.5 mm: where the chamfers' edges are
    low = (x[:, 0] < 3.5) | (x[:, 1] < 3.5)
    rim = np.flatnonzero(((x[:, 2] > 7.5) & ((x[:, 0] < 1e-6) | (x[:, 1] < 1e-6))) | ((x[:, 2] > 12.0 - 1e-6) & low))
    assert len(rim) > 20 and max(BRepExtrema_DistShapeShape(
        BRepBuilderAPI_MakeVertex(gp_Pnt(*[float(v) for v in x[n]])).Vertex(), shell).Value() for n in rim) < 1e-5
    assert any("no thin layer" in n for n in r.get("sweep_notes") or [])


# ---- PLAN-hex20: one smooth move for all the nodes near the steps ---------------------------------------------------
def test_a_node_of_the_skin_slides_in_its_face_and_a_far_node_stays():
    """A 4 x 4 x 2 grid of unit cubes; one node of the middle of an edge row is the step's and rises 0.5. The inner
    nodes beside it rise after it, less with distance; a node of the top face rises not at all (it slides in the
    face); nothing further than the reach moves."""
    from meshpipeline.engines import plate_taper as pt

    xyz, hexa = _grid(4, 4, 2)
    pinned = (np.abs(xyz[:, 0]) < 1e-9) & (np.abs(xyz[:, 2] - 1.0) < 1e-9)
    moved = xyz.copy()
    moved[pinned, 2] += 0.5
    out = pt._smooth(xyz, moved, pinned, hexa, np.zeros((0, 6), int), 2.5)
    d = out - xyz
    at = {tuple(int(round(v)) for v in p): k for k, p in enumerate(xyz)}
    assert np.allclose(d[pinned], [0.0, 0.0, 0.5])
    assert 0.5 > d[at[(1, 2, 1)], 2] > d[at[(2, 2, 1)], 2] > 0.0
    top = np.abs(xyz[:, 2] - 2.0) < 1e-9
    assert np.abs(d[top, 2]).max() < 1e-12 and np.abs(d[np.abs(xyz[:, 2]) < 1e-9, 2]).max() < 1e-12
    assert np.abs(d[xyz[:, 0] > 2.5 + 1e-9]).max() < 1e-12
    # the same solve whatever the order of the elements
    again = pt._smooth(xyz, moved, pinned, hexa[::-1], np.zeros((0, 6), int), 2.5)
    assert np.allclose(again, out, atol=1e-12)


def test_no_face_is_twisted_inside_the_corner_where_two_chamfers_meet(tmp_path):
    """Read on dev and in the lab (12 Dec): one row inside each mitred corner a face was twisted 25 degrees (8
    elements at 4 mm, 52 past a limit at 2 mm) - the corner's first inner node stayed while its three neighbours
    rose. With one smooth move nothing is past a limit, the mesh is still the body, and its skin is on the CAD."""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    pytest.importorskip("scipy")
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer

    from meshpipeline.engines import solid_shape as ss

    shape = _chamfered(4.0, _top(24.0))
    m, r, kinds = _build(shape, tmp_path, 4.0)
    th = r["tapered_holes"]
    assert set(kinds) == {"CHEXA"} and th["kept"] and th["mitres"] == {"corners": 4, "left": 0}, (kinds, th)
    assert th["rows_move"] == "smooth" and th["past_a_limit"] == 0 and th["rows_follow_past"][0] == 8, th
    got = ss.measure(m)
    assert got["invalid"] == 0 and got["past_any"] == 0 and got["figures"]["warp_deg"]["worst"] < 10.0
    # ... and the verdict's own comparison lists no row as past (dev, job e3465b85: "measured 45, limit at least 45"
    # stood under past a limit - a mitre's corners are AT 45 and 135 degrees)
    from meshpipeline.contracts.decision_record import limit_met

    missed = [row for row in ss.rows(got) if limit_met(row["measured"], row["op"], row["limit"]) is False]
    assert not missed, missed
    assert abs(r["mesh_volume_mm3"] - r["cad_volume_mm3"]) < 2e-3 * r["cad_volume_mm3"]
    x = np.asarray(m.nodes, float)
    shell = TopExp_Explorer(_solid(shape), TopAbs_SHELL).Current()
    # every node of the outer faces and of the top face near the chamfers is still on the body
    rim = np.flatnonzero((x[:, 0] < 1e-6) | (x[:, 1] < 1e-6) | ((x[:, 2] > 24.0 - 1e-6) & (x[:, 0] < 16.0)))
    assert len(rim) > 100 and max(BRepExtrema_DistShapeShape(
        BRepBuilderAPI_MakeVertex(gp_Pnt(*[float(v) for v in x[n]])).Vertex(), shell).Value() for n in rim) < 1e-5


# ---- PLAN-hex21: the same part gives the same count on every path ---------------------------------------------------
def test_a_count_a_hair_either_side_of_a_half_is_the_same_count():
    from meshpipeline.engines import plate_ring_grid as rg

    assert [rg.whole(v) for v in (1.5, 1.4999999999, 1.5000000001, 2.5, 2.4999999999)] == [2, 2, 2, 3, 3]
    assert [rg.whole(v) for v in (1.49, 1.51, 0.2, 3.0, 2.9999999999)] == [1, 2, 0, 3, 3]


def test_a_part_read_in_metres_and_scaled_is_meshed_as_the_part_itself(tmp_path):
    """Read on dev (12 Dec, job 7eb48893): this plate at 2 mm was 17,390 hexahedra through the product (its file in
    metres, scaled to millimetres) and 16,935 built from the shape - its 3 mm chamfer steps are 1.5 elements wide,
    and 2.9999999999 / 2 rounded the other way. Both paths now lay the same rows."""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from meshpipeline.engines import model_build as mb

    shape = _chamfered_and_sunk()
    there_and_back = mb.scaled(mb.scaled([shape], 0.001), 1000.0)[0]
    _m1, r1, kinds1 = _build(shape, tmp_path / "as_it_is", 2.0)
    _m2, r2, kinds2 = _build(there_and_back, tmp_path / "scaled", 2.0)
    assert kinds1 == kinds2 and set(kinds1) == {"CHEXA"}, (kinds1, kinds2)
    assert r1["layers"] == r2["layers"] and r1["tapered_holes"]["on_a_level"] == r2["tapered_holes"]["on_a_level"] == 0


def test_a_section_kept_from_before_the_count_rule_is_made_again(tmp_path):
    """PLAN-hex21, found in the lab the same day: a work folder that held a section laid out before the count rule
    gave the old rows back (two of four corners not mitred, 72 elements past a limit that a fresh folder did not
    have). The kept section's key names the count rule; one without it is not this section."""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from meshpipeline.engines import plate_ring_grid as rg

    reused = "the plate's quad mesh made earlier is reused"
    _m, first, kinds1 = _build(_sunk(), tmp_path, 4.0)
    _m, again, kinds2 = _build(_sunk(), tmp_path, 4.0)
    assert kinds1 == kinds2 and reused not in " ".join(first["flat_notes"]) and reused in " ".join(again["flat_notes"])
    kept = sorted(tmp_path.rglob("flat.npz"))
    assert kept
    for p in kept:
        z = dict(np.load(p, allow_pickle=False))
        assert rg.RULE_COUNT in str(z["key"])
        z["key"] = np.array(str(z["key"]).replace(f"|{rg.RULE_COUNT}", ""))          # (as written before the rule)
        np.savez(p, **z)
    _m, third, kinds3 = _build(_sunk(), tmp_path, 4.0)
    assert kinds3 == kinds1 and reused not in " ".join(third["flat_notes"])


# ---- PLAN-hex21, the same lesson at two more comparisons -----------------------------------------------------------
@pytest.mark.parametrize(("size", "levelled", "layered"), [(2.2, 4, 0), (2.0, 0, 4)])
def test_two_levels_just_under_half_an_element_apart_are_one_and_at_half_they_are_two(tmp_path, size, levelled,
                                                                                    layered):
    """Measured 12 Dec once every count was firm (PLAN-hex21): this plate's chamfer and countersink levels are 1 mm
    apart. At 2.2 mm that is 0.45 of an element: left as two levels it gave 172 elements past a limit, as one level
    none - every chamfer corner mitred. At 2 mm it is exactly half: two layers, and as steps 8 elements past (as one
    level 16); there the chamfers are made by tapered layers (PLAN-hex23) and nothing is past a limit. Both all
    hexahedra."""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from meshpipeline.engines import solid_shape as ss

    m, r, kinds = _build(_chamfered_and_sunk(), tmp_path, size)
    th = r["tapered_holes"]
    assert set(kinds) == {"CHEXA"} and th["kept"] and th["on_a_level"] == levelled, (kinds, th)
    assert th["mitres"] == {"corners": 0 if layered else 4, "left": 0} and th["past_a_limit"] == 0, th
    assert (th["layers"] or {}).get("edges", 0) == layered and (th.get("instead_of_past") or 0) == (8 if layered else 0)
    got = ss.measure(m)
    assert got["invalid"] == 0 and got["past_any"] == 0 and got["figures"]["aspect"]["worst"] <= 5.0


def test_a_chamfer_exactly_at_the_small_share_of_the_size_is_small_on_every_edge(tmp_path):
    """Found in the lab, 12 Dec: 1 mm chamfers at 2.5 mm are exactly FILL_BELOW of the size; edge by edge they
    measured either side of it - two edges filled, two not, one corner mitred, a hexahedron inside out, and the part
    fell to tetrahedra. AT the share is under it, on every edge."""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from meshpipeline.engines import plate_taper as pt
    from meshpipeline.engines import solid_shape as ss

    assert abs(pt.FILL_BELOW * 2.5 - 1.0) < 1e-12
    m, r, kinds = _build(_chamfered(1.0, _top(24.0)), tmp_path, 2.5)
    th = r["tapered_holes"]
    assert th["kept"] and th["edges"] == 4 and th["small_edges"] == 4 and "CTETRA" not in kinds, (kinds, th)
    assert ss.measure(m)["invalid"] == 0 and th["past_a_limit"] == 0


# ---- PLAN-hex23: a chamfer on an end face's edge by tapered layers --------------------------------------------------
def _top_ramp(width=2.0, height=2.0, top=4.0, at=0.0, run=(-1e9, 1e9), flip=False):
    """The chamfer on the x = `at` top edge of a block whose top is z = `top` (read with its two faces either way
    round), marked as made by tapered layers."""
    from meshpipeline.engines import plate_taper as pt

    z, x = np.array([0.0, 0, 1]), np.array([1.0, 0, 0])
    if flip:
        return pt.Ramp(up=-x, out=z, along=np.cross(-x, z), up_lo=-at - width, up_hi=-at, out_lo=top - height,
                       out_hi=top, run=run, fill=True, taper=True)
    return pt.Ramp(up=z, out=-x, along=np.cross(z, -x), up_lo=top - height, up_hi=top, out_lo=-at - width, out_hi=-at,
                   run=run, fill=True, taper=True)


@pytest.mark.parametrize("flip", [False, True])
def test_each_layers_outline_moves_in_onto_the_chamfer_and_the_rows_near_it_follow(flip):
    """A 12 x 3 x 4 block of unit hexahedra, a 2 x 2 chamfer on its x = 0 top edge: the outline's nodes go in by their
    height above the chamfer's lower edge (z = 2), the rows within six chamfer widths follow - squeezed most at the
    outline (to 0.7 of their spacing or more) and not at all where the reach ends, so the spacing grades with no
    jump - no node at or under the lower edge moves, and none moves up or along the edge."""
    from meshpipeline.engines import plate_taper as pt

    xyz, hexa = _grid(12, 3, 4)
    r = _top_ramp(flip=flip)
    z = np.array([0.0, 0, 1])
    out, rec, on = pt.taper_layers(xyz, hexa, np.zeros((0, 6), int), [r], z, 1e-9)
    assert rec["edges"] == 1 and rec["reach_mm"] == [12.0] and rec["moved_mm"] == 2.0
    assert pt.layer_lines([r], z) == [2.0]
    low = xyz[:, 2] <= 2.0
    assert np.allclose(out[low], xyz[low]) and np.allclose(out[:, 1:], xyz[:, 1:])
    far = xyz[:, 0] >= 12.0
    assert np.allclose(out[far], xyz[far])
    edge = (xyz[:, 0] == 0.0) & ~low
    assert np.allclose(out[edge, 0], xyz[edge, 2] - 2.0) and (on == edge).all()   # on the chamfer's own line
    row = (xyz[:, 2] == 4.0) & (xyz[:, 1] == 0.0)
    gaps = np.diff(np.sort(out[row, 0]))
    assert gaps[0] > 0.7 and (np.diff(gaps) > 0.0).all() and 0.93 < gaps[-1] < 1.0    # graded, no jump at the end
    p = out[hexa]
    vol = np.einsum("ij,ij->i", np.cross(p[:, 1] - p[:, 0], p[:, 3] - p[:, 0]), p[:, 4] - p[:, 0])
    assert (vol > 0.0).all()


def test_a_chamfer_with_no_room_for_its_rows_or_no_layer_line_on_its_lower_edge_is_not_tapered():
    """The rows stop at the nearest face that the move would carry off its place: with less than two chamfer widths to
    it (here the block's far side, 3 mm from a 2 mm chamfer) the layers are not tapered. Nor without a layer line on
    the chamfer's lower edge."""
    from meshpipeline.engines import plate_taper as pt

    z = np.array([0.0, 0, 1])
    xyz, hexa = _grid(3, 3, 4)
    with pytest.raises(ValueError, match="room"):
        pt.taper_layers(xyz, hexa, np.zeros((0, 6), int), [_top_ramp()], z, 1e-9)
    xyz, hexa = _grid(12, 3, 4)
    with pytest.raises(ValueError, match="layer line"):
        pt.taper_layers(xyz, hexa, np.zeros((0, 6), int), [_top_ramp(height=1.5)], z, 1e-9)
    # a hole's wall nearer than four widths ends the reach there: its nodes stay where they are
    open_ = hexa[~((xyz[hexa].mean(1)[:, 0] > 5.0) & (xyz[hexa].mean(1)[:, 0] < 7.0) & (xyz[hexa].mean(1)[:, 1] > 1.0)
                   & (xyz[hexa].mean(1)[:, 1] < 2.0))]
    out, rec, _on = pt.taper_layers(xyz, open_, np.zeros((0, 6), int), [_top_ramp()], z, 1e-9)
    assert rec["reach_mm"] == [5.0] and np.allclose(out[xyz[:, 0] >= 5.0], xyz[xyz[:, 0] >= 5.0])


def test_a_layer_line_is_put_on_a_chamfers_lower_edge_and_no_slab_gets_fewer_layers():
    """A 24 mm block: at 4 mm a line at 20 mm is one of its six layers already; at 5 mm (five layers) the line at 20
    leaves four layers under it and one over; a line at 22 mm at 4 mm is a seventh layer of 2 mm."""
    pytest.importorskip("OCP")
    from tests.fea_fixtures import _box

    from meshpipeline.engines import plate_prism as pp
    from meshpipeline.engines import plate_sweep as ps

    pr = pp.read(_solid(_box(0, 0, 0, 40.0, 30.0, 24.0)), axis=np.array([0.0, 0, 1]))
    base = float(pr.origin @ pr.axis)                    # (levels are counted from the prism's own origin)

    def at(size, lines):
        return np.array(ps.layers_through(pr, size, None, 2, [v - base for v in lines])) + base

    assert np.allclose(at(4.0, [20.0]), [0, 4, 8, 12, 16, 20, 24], atol=1e-6)
    assert np.allclose(at(5.0, [20.0]), [0, 5, 10, 15, 20, 24], atol=1e-6)
    assert np.allclose(at(4.0, [22.0]), [0, 22 / 6, 44 / 6, 11, 88 / 6, 110 / 6, 22, 24], atol=1e-6)
    assert np.allclose(at(4.0, [24.0, 0.0, 30.0]), [0, 4, 8, 12, 16, 20, 24], atol=1e-6)


def test_only_a_chamfer_on_an_end_faces_edge_that_is_not_small_is_made_by_tapered_layers():
    """The four top edges of the drilled block (4 mm) are; the same chamfers at a size they are smaller than an
    element at stay one line of nodes; a chamfer on an upright edge is part of the section and is never one."""
    pytest.importorskip("OCP")
    from meshpipeline.engines import plate_prism as pp
    from meshpipeline.engines import plate_taper as pt

    z = np.array([0.0, 0, 1])
    solid = _solid(_chamfered(4.0, _top(24.0)))
    body, feats = pt.tapering(solid, z, 2.0)
    assert sum(isinstance(f, pt.Ramp) and f.taper and f.fill for f in feats) == 4
    assert abs(pp.volume(body) - (100 * 60 * 24 - 2 * math.pi * 36 * 24)) < 1e-3 * pp.volume(body)   # the edges sharp
    assert pt.layer_lines(feats, z) == [20.0] and pt.layer_lines(feats, -z) == [-20.0]
    assert pt.tapering(solid, z, 12.0) is None
    assert pt.tapering(solid, np.array([1.0, 0, 0]), 2.0) is not None      # (seen along x, two of them are end edges)
    assert pt.tapering(_solid(_chamfered(4.0, _upright)), z, 2.0) is None


def test_a_wide_chamfer_on_a_fine_mesh_is_tapered_layers_with_nothing_past_a_limit(tmp_path):
    """Measured 12 Dec: a 4 mm chamfer at 1.5 mm built as a step with mitred corners left 40 elements past the edge
    ratio limit (152 at 1 mm) - each mitre's corner element is the chamfer's width and one element long. In tapered
    layers nothing is past a limit, the mesh is the body, and its skin is on the CAD."""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer

    from meshpipeline.contracts.decision_record import limit_met
    from meshpipeline.engines import solid_shape as ss

    shape = _chamfered(4.0, _top(24.0))
    m, r, kinds = _build(shape, tmp_path, 1.5)
    th = r["tapered_holes"]
    assert set(kinds) == {"CHEXA"} and th["kept"] and th["layers"]["edges"] == 4, (kinds, th)
    assert th["past_a_limit"] == 0 and th["instead_of_past"] >= 1 and th["small_edges"] == 0, th
    assert th["mitres"] in ({}, {"corners": 0, "left": 0}) and "size_fitted" not in r and r["size_mm"] == 1.5
    got = ss.measure(m)
    assert got["invalid"] == 0 and got["past_any"] == 0 and got["figures"]["aspect"]["worst"] < 3.0
    assert not [row for row in ss.rows(got) if limit_met(row["measured"], row["op"], row["limit"]) is False]
    assert abs(r["mesh_volume_mm3"] - r["cad_volume_mm3"]) < 2e-3 * r["cad_volume_mm3"]
    x = np.asarray(m.nodes, float)
    shell = TopExp_Explorer(_solid(shape), TopAbs_SHELL).Current()
    rim = np.flatnonzero(((x[:, 2] > 20.0 - 1e-6) & ((x[:, 0] < 4.0 + 1e-6) | (x[:, 1] < 4.0 + 1e-6)))
                         & ((x[:, 2] - 20.0 >= np.minimum(x[:, 0], x[:, 1]) - 1e-6) | (x[:, 2] > 24.0 - 1e-6)))
    assert len(rim) > 300 and max(BRepExtrema_DistShapeShape(
        BRepBuilderAPI_MakeVertex(gp_Pnt(*[float(v) for v in x[n]])).Vertex(), shell).Value() for n in rim) < 1e-5


def test_a_chamfer_meshed_well_as_a_step_stays_a_step(tmp_path):
    """Tapered layers are only made when the step's mesh has an element past a limit: at 4 mm it has none, and the
    mesh is the one it was (1,924 hexahedra, four mitred corners)."""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    _m, r, kinds = _build(_chamfered(4.0, _top(24.0)), tmp_path, 4.0)
    th = r["tapered_holes"]
    assert kinds == {"CHEXA": 1924} and th["kept"] and not th["layers"] and "layers_tried" not in th, (kinds, th)
    assert th["mitres"] == {"corners": 4, "left": 0} and th["past_a_limit"] == 0


def test_a_layer_line_just_off_a_chamfers_lower_edge_is_lifted_onto_it_at_the_outline():
    """PLAN-hex28. A 12 x 3 x 4 block of unit hexahedra, a chamfer on its x = 0 top edge whose lower edge is at 2.25 -
    a quarter above the layer line at 2: with `lift` that line is the chamfer's (on the edge at the outline, a
    straight slope back to its own height where the reach ends, nothing under it moved); without, no layer line."""
    from meshpipeline.engines import plate_taper as pt

    xyz, hexa = _grid(12, 3, 4)
    r, z = _top_ramp(height=1.75), np.array([0.0, 0, 1])
    with pytest.raises(ValueError, match="layer line"):
        pt.taper_layers(xyz, hexa, np.zeros((0, 6), int), [r], z, 1e-9)
    with pytest.raises(ValueError, match="layer line"):
        pt.taper_layers(xyz, hexa, np.zeros((0, 6), int), [r], z, 1e-9, lift=0.2)
    out, rec, _on = pt.taper_layers(xyz, hexa, np.zeros((0, 6), int), [r], z, 1e-9, lift=0.3)
    assert rec["line_lifted_mm"] == 0.25 and rec["reach_mm"] == [12.0]
    line = xyz[:, 2] == 2.0
    assert np.allclose(out[line, 2], 2.0 + 0.25 * np.clip(1.0 - xyz[line, 0] / 12.0, 0.0, 1.0))
    assert np.allclose(out[line, :2], xyz[line, :2]) and np.allclose(out[xyz[:, 2] < 2.0], xyz[xyz[:, 2] < 2.0])
    edge = (xyz[:, 0] == 0.0) & (xyz[:, 2] > 2.0)
    assert np.allclose(out[edge, 0], (xyz[edge, 2] - 2.25) * 2.0 / 1.75)          # on the chamfer's own face
    p = out[hexa]
    assert (np.einsum("ij,ij->i", np.cross(p[:, 1] - p[:, 0], p[:, 3] - p[:, 0]), p[:, 4] - p[:, 0]) > 0.0).all()
    _out, rec, _on = pt.taper_layers(xyz, hexa, np.zeros((0, 6), int), [_top_ramp()], z, 1e-9, share=0.5)
    assert rec["reach_mm"] == [6.0] and "line_lifted_mm" not in rec               # (the rows follow over half of it)


def test_a_line_nearer_a_slabs_level_than_asked_makes_no_layer_of_its_own():
    """PLAN-hex28. A 24 mm block at 6 mm: a line at 23 is a fifth layer 1 mm thin - left out when lines within 1.5 mm
    of a level the slab has are not to be layers; a line at 20 stays."""
    pytest.importorskip("OCP")
    from tests.fea_fixtures import _box

    from meshpipeline.engines import plate_prism as pp
    from meshpipeline.engines import plate_sweep as ps

    pr = pp.read(_solid(_box(0, 0, 0, 40.0, 30.0, 24.0)), axis=np.array([0.0, 0, 1]))
    base = float(pr.origin @ pr.axis)
    assert np.allclose(np.array(ps.layers_through(pr, 6.0, None, 2, [23.0 - base])) + base, [0, 23 / 4, 46 / 4, 69 / 4, 23, 24])
    assert np.allclose(np.array(ps.layers_through(pr, 6.0, None, 2, [23.0 - base], near=1.5)) + base, [0, 6, 12, 18, 24])
    assert np.allclose(np.array(ps.layers_through(pr, 6.0, None, 2, [20.0 - base], near=1.5)) + base, [0, 20 / 3, 40 / 3, 20, 24])


@pytest.mark.parametrize("size", [5.0, 6.0, 7.0])
def test_a_chamfer_a_millimetre_over_a_countersinks_end_makes_no_thin_layer_at_a_coarse_size(tmp_path, size):
    """PLAN-hex28. The plate of `_chamfered_and_sunk` (chamfer's lower edge at 9 mm, countersinks end at 8 mm): the
    two levels made a layer 1 mm thin across the whole plate - past the edge ratio limit from 5 mm up (measured 12
    Dec on the product's route: 248 of 1,120 elements at 7 mm, longest edge over shortest 12.2; 48 at 6 mm). Now the
    line at 8 is lifted onto the chamfer's edge at the outline: no layer under 3 mm, no element past the edge ratio."""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from meshpipeline.engines import solid_shape as ss

    m, r, kinds = _build(_chamfered_and_sunk(), tmp_path, size)
    th = r["tapered_holes"]
    assert set(kinds) == {"CHEXA"} and th["kept"] and th["layers"]["edges"] == 4, (kinds, th)
    assert th["layers"]["line_lifted_mm"] == 1.0, th
    x = np.asarray(m.nodes, float)
    wall = np.unique(np.round(x[(x[:, 0] < 1e-6) & (np.abs(x[:, 1] - 40.0) < 12.0), 2], 6))
    assert wall[0] == 0.0 and wall[-1] == 9.0 and np.diff(wall).min() > 3.0, wall
    got = ss.measure(m)
    assert got["invalid"] == 0 and got["figures"]["aspect"]["past"] == 0 and got["past_any"] <= (0 if size == 5.0 else 8), got["figures"]
    assert abs(r["mesh_volume_mm3"] - r["cad_volume_mm3"]) < 2e-3 * r["cad_volume_mm3"]


# ---- PLAN-hex30: a small chamfer's nodes stay on their own columns where a row meets its edge at a slant ------------
def _small_ramp(size=0.4, top=3.0):
    """A chamfer `size` x `size` on the x = 0 top edge of a block whose top is z = `top`, smaller than an element."""
    from meshpipeline.engines import plate_taper as pt

    z, x = np.array([0.0, 0, 1]), np.array([1.0, 0, 0])
    return pt.Ramp(up=z, out=-x, along=np.cross(z, -x), up_lo=top - size, up_hi=top, out_lo=-size, out_hi=0.0,
                   run=(-1e9, 1e9), fill=True)


@pytest.mark.parametrize("slant", [0.5, -0.7])
def test_a_small_chamfers_nodes_go_onto_it_along_their_columns_where_a_row_meets_its_edge_at_a_slant(slant):
    """A 4 x 3 x 3 block of unit hexahedra whose rows leave the x = 0 edge at a slant (a ring run out to the edge
    does that), a 0.4 mm chamfer on that top edge. Its nodes go down their own columns to the chamfer's lower edge:
    none moves in the layout, the nodes under each keep the layers even, and no other node moves."""
    from meshpipeline.engines import plate_taper as pt

    xyz, hexa = _grid(4, 3, 3)
    xyz[:, 1] += slant * xyz[:, 0]
    out, recs = pt.move_onto(xyz, [_small_ramp()], 1e-6, hexa=hexa, follow=1.0)
    assert recs[0].get("columns") is True and recs[0]["moved_mm"] == pytest.approx(0.4)
    on_edge = np.abs(xyz[:, 0]) < 1e-9
    assert np.abs(out[:, :2] - xyz[:, :2]).max() < 1e-12                       # no node moves in the layout
    assert np.abs(out[~on_edge] - xyz[~on_edge]).max() < 1e-12
    assert np.allclose(out[on_edge, 2], xyz[on_edge, 2] * 2.6 / 3.0)            # the column's layers stay even
    smooth, _recs = pt.move_onto(xyz, [_small_ramp()], 1e-6, hexa=hexa, follow="smooth")
    assert np.allclose(smooth[on_edge], out[on_edge])


def test_a_small_chamfers_nodes_go_straight_onto_it_where_the_rows_meet_its_edge_squarely(monkeypatch):
    """The same block with its rows square to the edge: as before PLAN-hex30 - each node of the edge goes to the
    middle of the chamfer. And with the rule off, slanted rows are as before too."""
    from meshpipeline.engines import plate_taper as pt

    xyz, hexa = _grid(4, 3, 3)
    out, recs = pt.move_onto(xyz, [_small_ramp()], 1e-6, hexa=hexa, follow=1.0)
    top = (np.abs(xyz[:, 0]) < 1e-9) & (np.abs(xyz[:, 2] - 3.0) < 1e-9)
    assert "columns" not in recs[0]
    assert np.allclose(out[top, 0], 0.2) and np.allclose(out[top, 2], 2.8)
    monkeypatch.setattr(pt, "COLUMN_FROM", 0.0)
    xyz[:, 1] += 0.5 * xyz[:, 0]
    off, recs = pt.move_onto(xyz, [_small_ramp()], 1e-6, hexa=hexa, follow=1.0)
    assert "columns" not in recs[0] and np.allclose(off[top, 0], 0.2) and np.allclose(off[top, 2], 2.8)


def test_a_face_folded_at_a_corner_where_two_small_chamfers_meet_is_cut_from_that_corner():
    """PLAN-hex30: the corner column's top face has three nodes on the chamfers' lower edges and one on the top
    face, a whole element in - neither diagonal's middle is on the body, so by its gaps alone the face is left
    whole. Told which node is on both chamfers, the column is cut on the diagonal from it."""
    from meshpipeline.engines import plate_taper as pt

    xyz, hexa = _grid(1, 1, 2)
    low = (xyz[:, 2] == 2.0) & ((xyz[:, 0] == 0.0) | (xyz[:, 1] == 0.0))
    xyz[low, 2] = 1.6
    corner = (xyz[:, 0] == 0.0) & (xyz[:, 1] == 0.0) & low

    def gap(_p):
        return 0.3

    none = np.zeros((0, 6), int)
    assert pt.split_creased(xyz, hexa, none, gap)[2] == {"columns": 0, "wedges": 0, "left": 1}
    hx, pn, got = pt.split_creased(xyz, hexa, none, gap, ends=corner)
    assert got == {"columns": 1, "wedges": 4, "left": 0} and len(hx) == 0 and len(pn) == 4
    far = int(np.flatnonzero((xyz == [1.0, 1.0, 2.0]).all(axis=1))[0])
    top_wedges = [w for w in pn.tolist() if far in w]
    assert len(top_wedges) == 2 and all(int(np.flatnonzero(corner)[0]) in w for w in top_wedges)


def test_the_nodes_on_two_small_chamfers_are_the_ends_of_their_crease():
    from meshpipeline.engines import plate_taper as pt

    xyz, _hexa = _grid(3, 3, 3)
    z, x, y = np.array([0.0, 0, 1]), np.array([1.0, 0, 0]), np.array([0.0, 1, 0])
    two = [_small_ramp(),
           pt.Ramp(up=z, out=-y, along=np.cross(z, -y), up_lo=2.6, up_hi=3.0, out_lo=-0.4, out_hi=0.0,
                   run=(-1e9, 1e9), fill=True)]
    ends = pt.crease_ends(xyz, two, 1e-6)
    assert xyz[ends].tolist() == [[0.0, 0.0, 3.0]]
    assert not pt.crease_ends(xyz, [_small_ramp()], 1e-6).any() and x is not None


def test_a_chamfered_plate_with_countersinks_near_its_edges_is_within_every_limit_when_coarse(tmp_path):
    """PLAN-hex30 (read on dev at 8 mm: warp 23.93 on 28 elements, scaled Jacobian 0.493, a corner of 141 degrees).
    The 3 mm chamfer is under 0.4 of an element and each countersink's ring is run out to the chamfered edge: the
    chamfers' nodes stay on their own columns and the four corner columns are cut on their crease."""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from meshpipeline.engines import solid_shape as ss

    m, r, kinds = _build(_chamfered_and_sunk(), tmp_path, 8.0)
    th = r["tapered_holes"]
    assert th["kept"] and th["small_edges"] == 4 and th["on_columns"] == 4 and th["past_a_limit"] == 0, th
    assert th["creases"].get("kept") and set(kinds) <= {"CHEXA", "CPENTA"}, (th["creases"], kinds)
    assert kinds["CPENTA"] <= 0.07 * kinds["CHEXA"], kinds
    got = ss.measure(m)
    assert got["invalid"] == 0 and got["past_any"] == 0, got["figures"]
    assert abs(r["mesh_volume_mm3"] - r["cad_volume_mm3"]) < 2.5e-2 * r["cad_volume_mm3"]
    assert any("own column" in n for n in r.get("sweep_notes") or [])

