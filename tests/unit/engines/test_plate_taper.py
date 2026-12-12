# Responsibility: Pin PLAN-hex13 (a round face with a hole in its middle - a counterbore's floor - is rings of quads,
# and two holes near each other share the room between them) and PLAN-hex14 (a countersunk hole is bricks: its cone
# squared into a step, the step's nodes moved onto the cone). Generated shapes only.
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
