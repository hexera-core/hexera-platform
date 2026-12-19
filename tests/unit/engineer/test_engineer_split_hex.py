# Responsibility: Verify that hexahedra by splitting tetrahedra are never inverted (19 Dec: gmsh's own split put new
#                 nodes across a hole's seam and folded 4 hexahedra on the 2 mm bracket, worst -44): the split is made
#                 straight, new nodes go onto the CAD by their closest point, and a node that folds or spoils its
#                 hexahedra stays straight; the build says so.
# Boundaries: the bracket from synthetic_parts meshed by gmsh in this process (no route child, no model).
# Collaborates with: meshpipeline.engineer.split_hex, meshpipeline.engineer.routes.gmsh_fea.
from __future__ import annotations

import importlib.util

import numpy as np
import pytest

pytestmark = pytest.mark.skipif(not importlib.util.find_spec("gmsh"), reason="gmsh")


def _tets(gmsh, cad, size: float) -> None:
    gmsh.initialize(["-noenv"])
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.occ.importShapes(str(cad))
    gmsh.model.occ.synchronize()
    gmsh.option.setNumber("Mesh.MeshSizeMax", size)
    gmsh.option.setNumber("Mesh.MeshSizeMin", size)
    gmsh.option.setNumber("Mesh.Algorithm", 6)
    gmsh.option.setNumber("Mesh.Algorithm3D", 1)
    gmsh.option.setNumber("Mesh.Optimize", 1)
    gmsh.model.mesh.generate(3)


def _inverted(gmsh) -> int:
    tags, _n = gmsh.model.mesh.getElementsByType(5)
    return int((np.asarray(gmsh.model.mesh.getElementQualities(list(tags), "minSJ")) <= 0).sum())


def test_gmsh_split_folds_the_bracket_hole_and_ours_keeps_every_hexahedron_valid(tmp_path):
    import gmsh
    from tests.unit.engineer import synthetic_parts as SP

    from meshpipeline.engineer import split_hex as SPLIT
    cad = SP.bracket_with_holes(tmp_path)
    # gmsh's own split of the 4 mm tetrahedra (2 mm hexahedra): new nodes put across the hole's seam fold some
    _tets(gmsh, cad, 4.0)
    gmsh.option.setNumber("Mesh.SubdivisionAlgorithm", 2)
    gmsh.model.mesh.refine()
    theirs = _inverted(gmsh)
    gmsh.finalize()
    _tets(gmsh, cad, 4.0)
    try:
        rec = SPLIT.split(gmsh, 0.1)
        assert _inverted(gmsh) == 0 and rec["inverted"] == 0
        assert rec["as_gmsh_placed"] > 0 and rec["under_floor"] == 0     # gmsh's places stand, bar the few moved
        # the holes' walls: every node on them (old or new, not kept straight) sits on the 4 mm radius
        for _d, ent in gmsh.model.getEntities(2):
            _t, xyz, _p = gmsh.model.mesh.getNodes(2, ent, includeBoundary=False)
            p = np.asarray(xyz, float).reshape(-1, 3)
            for cx in (15.0, 65.0):
                r = np.hypot(p[:, 0] - cx, p[:, 1] - 20.0)
                on_hole = np.abs(r - 4.0) < 0.5
                if len(p) > 10 and on_hole.mean() > 0.9:          # a hole wall, not the top round it
                    assert np.quantile(np.abs(r[on_hole] - 4.0), 0.9) < 1e-6
        assert gmsh.option.getNumber("Mesh.SecondOrderLinear") == 0          # the option is left as it was
        assert rec["worst"] > 0
    finally:
        gmsh.finalize()
    assert theirs > 0, "gmsh's own split no longer folds the bracket: this test no longer shows the fix"
    if rec["moved"]:
        assert "moved toward straight" in SPLIT.words(rec) and rec["off_cad_mm"] <= rec["off_cad_mm_before"]
    else:
        assert SPLIT.words(rec) == ""


def _flange(gmsh, folder):
    """A 60 mm disc 8 mm thick with a 20 mm bore and six 6 mm bolt holes (the 19 Dec proof part)."""
    import math
    gmsh.initialize(["-noenv"])
    gmsh.option.setNumber("General.Terminal", 0)
    d = gmsh.model.occ.addCylinder(0, 0, 0, 0, 0, 8, 30)
    cut = [(3, gmsh.model.occ.addCylinder(0, 0, -1, 0, 0, 10, 10))]
    for k in range(6):
        a = 2 * math.pi * k / 6
        cut.append((3, gmsh.model.occ.addCylinder(22 * math.cos(a), 22 * math.sin(a), -1, 0, 0, 10, 3)))
    gmsh.model.occ.cut([(3, d)], cut)
    gmsh.model.occ.synchronize()
    path = folder / "flange.brep"
    gmsh.write(str(path))
    gmsh.finalize()
    return path


@pytest.mark.parametrize("size", [4.0, 6.0, 8.0])
def test_a_holed_flange_split_has_no_inverted_hexahedron(tmp_path, size):
    import gmsh

    from meshpipeline.engineer import split_hex as SPLIT
    cad = _flange(gmsh, tmp_path)
    _tets(gmsh, cad, size)
    try:
        rec = SPLIT.split(gmsh, 0.1)
        assert _inverted(gmsh) == 0 and rec["inverted"] == 0, rec
    finally:
        gmsh.finalize()


def test_corner_jacobians_read_a_cube_as_one_and_its_mirror_as_minus_one():
    from meshpipeline.engineer import split_hex as SPLIT
    cube = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float)
    assert np.allclose(SPLIT.corner_jacobians(cube[None]), 1.0)
    mirror = cube[[0, 3, 2, 1, 4, 7, 6, 5]]                    # the same shape, numbered inside out
    assert np.allclose(SPLIT.corner_jacobians(mirror[None]), -1.0)


@pytest.mark.parametrize("order", [1, 2])
def test_our_renumbering_turns_8_and_27_node_hexahedra_inside_out_and_back_without_gmsh_reverse(tmp_path, order):
    import gmsh
    from tests.unit.engineer import synthetic_parts as SP

    from meshpipeline.engineer import split_hex as SPLIT
    cad = SP.bracket_with_holes(tmp_path)
    _tets(gmsh, cad, 6.0)
    try:
        gmsh.option.setNumber("Mesh.SubdivisionAlgorithm", 2)
        gmsh.model.mesh.refine()
        if order == 2:
            gmsh.model.mesh.setOrder(2)
        kind = int(gmsh.model.mesh.getElementTypes(3)[0])
        tags = [int(t) for t in gmsh.model.mesh.getElementsByType(kind)[0][:5]]
        q0 = np.asarray(gmsh.model.mesh.getElementQualities(tags, "minSICN"))
        nodes = len(gmsh.model.mesh.getNodes()[0])
        assert SPLIT.renumber(gmsh, set(tags)) == 5
        assert (np.asarray(gmsh.model.mesh.getElementQualities(tags, "minSICN")) < 0).all()
        SPLIT.renumber(gmsh, set(tags))
        assert np.allclose(gmsh.model.mesh.getElementQualities(tags, "minSICN"), q0)
        assert len(gmsh.model.mesh.getNodes()[0]) == nodes                    # nothing lost on the way
    finally:
        gmsh.finalize()


def test_the_20_node_mirror_keeps_each_edge_node_between_its_corners():
    from meshpipeline.engineer import split_hex as SPLIT
    m = SPLIT.mirror_order(20)
    assert sorted(m) == list(range(20))
    for k, (a, b) in enumerate(SPLIT.HEX_EDGE_NODES):
        old = SPLIT.HEX_EDGE_NODES[m[8 + k] - 8]
        assert {m[a], m[b]} == set(old)
