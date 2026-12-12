# Responsibility: Pin PLAN-hex16 (the small-box fallback: a body no sweep takes whole is our hexahedra in rows
# everywhere but in a small box round each face in the way; the boxes' tetrahedra share the hexahedra's own nodes
# through a pyramid on every hexahedron face of the joint). Generated shapes only.
# Boundaries: the builds run engines/plate_carve and the product's own model builder; gmsh in this process.
from __future__ import annotations

import numpy as np
import pytest

HEX = {"bodies": {"Part_1": {"treatment": "solid_hex"}}}


def _solid(shape):
    from meshpipeline.engines import plate_prism as pp

    return pp.solids_of(shape)[0]


def _wedge(pts, y0, dy):
    """A triangle in the x-z plane pushed along y."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.gp import gp_Pnt, gp_Vec

    poly = BRepBuilderAPI_MakePolygon()
    for x, z in pts:
        poly.Add(gp_Pnt(x, y0, z))
    poly.Close()
    return BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(poly.Wire()).Face(), gp_Vec(0, dy, 0)).Shape()


def _gusset():
    """An L-bracket stiffened by a triangular rib in its middle, two holes through the flat leg."""
    from tests.fea_fixtures import _box, _cut, _cyl, _fuse

    s = _fuse(_box(0, 0, 0, 80, 60, 10), _box(0, 0, 10, 10, 60, 50))
    s = _fuse(s, _wedge(((10, 10), (50, 10), (10, 50)), 26, 8))
    for y in (12, 48):
        s = _cut(s, _cyl(62, y, 0, 4.0, 10.0))
    return s


def _boss():
    """A drilled plate with a drilled round boss and a cone at the boss's foot, four holes in the plate's corners."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCone
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from tests.fea_fixtures import _box, _cut, _cyl, _fuse

    s = _fuse(_box(0, 0, 0, 100, 80, 10), _cyl(50, 40, 10, 16.0, 18.0))
    s = _fuse(s, BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(50, 40, 10), gp_Dir(0, 0, 1)), 20.0, 16.0, 4.0).Shape())
    s = _cut(s, _cyl(50, 40, 0, 7.0, 28.0))
    for x, y in ((15, 15), (85, 15), (15, 65), (85, 65)):
        s = _cut(s, _cyl(x, y, 0, 4.0, 10.0))
    return s


def _in_a_box(p, corners, tol=1e-6):
    return any(all(c[k] - tol <= p[k] <= c[k + 3] + tol for k in range(3)) for c in corners)


@pytest.mark.parametrize(("make", "size", "rows"), [(_gusset, 4.0, True), (_gusset, 2.0, True), (_boss, 4.0, False)])
def test_the_rows_stay_and_the_tetrahedra_get_a_small_box(tmp_path, make, size, rows):
    """PLAN-hex16. Before (gusset bracket, 4 mm): free quads over the whole base (quad corners 40.6 - 155 degrees)
    and tetrahedra through the whole height of every column a feature stood in."""
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from meshpipeline.engines import plate_carve as pc
    from meshpipeline.engines import plate_prism as pp
    from meshpipeline.engines.model_deck import solid_volumes

    solid = _solid(make())
    got = pc.mesh_carved(solid, tmp_path, size_mm=size)
    assert got is not None
    r, sb = got.record, got.record["small_boxes"]
    assert sb["rule"] == pc.RULE_CARVE and sb["boxes"] >= 1
    assert set(got.blocks) >= {"CHEXA", "CTETRA", "CPYRAM"}
    # the body: every element has volume, the volume and the outside are the CAD's (a crack would show as area)
    assert all((solid_volumes(got.xyz, c, k) > 0).all() for k, c in got.blocks.items())
    assert abs(r["mesh_volume_mm3"] / pp.volume(solid) - 1.0) < 0.005
    assert abs(r["free_face_area_mm2"] / pp.area(solid) - 1.0) < 0.005
    # one mesh: a pyramid sits on every hexahedron face of a joint (a wedge's triangle there meets a tetrahedron)
    assert 0 <= sb["joint_faces"] - r["pyramids"] <= 2 * len(got.blocks.get("CPENTA", ()))
    # tetrahedra and pyramids only inside the boxes; the boxes hold a small share of the body
    for kind in ("CTETRA", "CPYRAM"):
        mids = got.xyz[got.blocks[kind]].mean(axis=1)
        assert all(_in_a_box(p, sb["corners"]) for p in mids), kind
    assert sb["share_of_volume"] < 0.3
    # the rest is hexahedra laid in rows (the boss's own top is a bare ring: free quads there, said)
    assert (sb["pieces_not_in_rows"] == 0) is rows


def test_a_box_side_never_runs_through_the_ring_of_a_hole():
    """A box's side is a step line of the section the rows are laid on, right across it: through a hole's ring
    there is no layout. The side is pulled in towards its face (the gusset's rib ends 12 mm from two holes)."""
    pytest.importorskip("OCP")
    from meshpipeline.engines import plate_carve as pc
    from meshpipeline.engines import plate_prism as pp
    from meshpipeline.engines import plate_ring_grid as rg

    solid = _solid(_gusset())
    pr = pp.read(solid, fill_cross_holes=False)
    (lo, hi), = pc.boxes_of(solid, pr, 4.0, row_room=True)
    keep = 4.0 + rg.ring_width(4.0, 4.0) + rg.ROW_ROOM * 4.0
    assert hi[0] <= 62.0 - keep and hi[0] >= 50.0 + pc.CARVE_MARGIN_MIN * 4.0       # (off the ring, still past the rib)
    assert lo[1] >= 12.0 + keep and hi[1] <= 48.0 - keep
    assert lo[1] <= 26.0 - pc.CARVE_MARGIN_MIN * 4.0 and hi[1] >= 34.0 + pc.CARVE_MARGIN_MIN * 4.0


def test_a_body_with_no_face_in_the_way_is_not_this_route(tmp_path):
    pytest.importorskip("OCP")
    from tests.fea_fixtures import _box, _cut, _cyl

    from meshpipeline.engines import plate_carve as pc

    assert pc.mesh_carved(_solid(_cut(_box(0, 0, 0, 60, 40, 10), _cyl(30, 20, 0, 4.0, 10.0))), tmp_path, size_mm=4.0) is None


def test_the_inner_nodes_are_moved_only_to_better_places():
    """The quality pass: a pyramid's low tip goes to a fair height over its base and the worst element at it gets
    better; a node under free_from never moves."""
    from meshpipeline.engines import plate_carve as pc
    from meshpipeline.engines import solid_shape as ss

    xyz = np.array([[0.0, 0, 0], [4, 0, 0], [4, 4, 0], [0, 4, 0], [2.0, 2.0, 0.2]])
    blocks = {"CPYRAM": np.array([[0, 1, 2, 3, 4]])}
    held = xyz[:4].copy()
    before = float(ss.element_measures(xyz, blocks["CPYRAM"], "CPYRAM")["scaled_jacobian"].min())
    moved = pc._relax(xyz, blocks, 4)
    after = float(ss.element_measures(xyz, blocks["CPYRAM"], "CPYRAM")["scaled_jacobian"].min())
    assert moved >= 1 and after > before and np.array_equal(xyz[:4], held)
    assert 1.0 < xyz[4, 2] < 3.5


def test_the_builder_takes_the_small_boxes_before_the_older_fallback(tmp_path):
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from meshpipeline.engines import model_build as mb
    from meshpipeline.engines import solid_shape as ss

    m, rec = mb.build(None, tmp_path, solids=[_solid(_gusset())], spec_raw=HEX, whole_size_mm=4.0, hand_over=True)
    r = rec["bodies"]["Part_1"]
    assert r["mesh"] == "swept hexahedra with a local tetrahedra fallback"
    assert r["small_boxes"]["rule"] == "PLAN-hex16" and r["small_boxes"]["pieces_not_in_rows"] == 0
    q = ss.measure(m)
    assert q["invalid"] == 0
    fig = q["figures"]
    assert fig["min_angle_quad"]["past"] == 0 and fig["max_angle_quad"]["past"] == 0     # (before: 16 and 56 past)
