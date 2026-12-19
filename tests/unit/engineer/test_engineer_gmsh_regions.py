# Responsibility: Verify that a size in a cylinder or a cone region (and a box, sphere or point) is carried out by gmsh: the region's own field holds the size inside it and grows to the size outside past its side and its ends, on the gmsh routes' wall sizing and the gmsh flow route's air.
from __future__ import annotations

import numpy as np
import pytest

gmsh = pytest.importorskip("gmsh")

from meshpipeline.engineer.gmsh_sizes import REGION_KINDS, _ref_kind, axis_region_expr, region_field  # noqa: E402


def _edges_near(ref: dict, inside: float, outside: float, thickness: float, points) -> list[float]:
    """Mesh a 120 mm box with one region field as the background and give the mean tetrahedron edge near each point."""
    gmsh.initialize(["-noenv"], interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("regions")
        gmsh.model.occ.addBox(0, 0, 0, 120, 120, 120)
        gmsh.model.occ.synchronize()
        f = region_field(gmsh.model.mesh.field, ref, inside, outside, thickness)
        gmsh.model.mesh.field.setAsBackgroundMesh(f)
        for opt in ("Mesh.MeshSizeExtendFromBoundary", "Mesh.MeshSizeFromPoints", "Mesh.MeshSizeFromCurvature"):
            gmsh.option.setNumber(opt, 0)
        gmsh.model.mesh.generate(3)
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        X = np.asarray(xyz).reshape(-1, 3)
        idx = {int(t): i for i, t in enumerate(tags)}
        _types, en = gmsh.model.mesh.getElementsByType(4)
        T = np.array([idx[int(v)] for v in en]).reshape(-1, 4)
    finally:
        gmsh.finalize()
    C = X[T].mean(axis=1)
    e = np.mean([np.linalg.norm(X[T[:, i]] - X[T[:, j]], axis=1) for i, j in ((0, 1), (1, 2), (2, 3), (0, 3))], axis=0)
    out = []
    for p in points:
        near = np.linalg.norm(C - np.asarray(p, float), axis=1) < 5.0
        out.append(float(e[near].mean()))
    return out


def test_every_region_kind_is_a_region_to_the_sizer():
    for ref in ({"box": [0, 0, 0, 1, 1, 1]}, {"sphere": [0, 0, 0, 1]}, {"point": [0, 0, 0], "radius_mm": 1},
                {"cylinder": [0, 0, 0, 1, 0, 0, 1]}, {"cone": [0, 0, 0, 1, 0, 0, 1, 0]}):
        assert _ref_kind(ref)[0] in REGION_KINDS and _ref_kind(ref)[0] == next(iter(ref))


def test_a_cone_region_holds_its_size_inside_and_grows_out_past_its_side_and_ends():
    """A cone from (30, 60, 60) r 20 to (90, 60, 60) r 6 at 3 mm, 12 mm elsewhere, a 10 mm ramp: fine inside at both
    ends, coarse well past its side and past its tip on the axis (gmsh's Frustum field meshed nothing; 18 Dec)."""
    cone = {"cone": [30, 60, 60, 90, 60, 60, 20, 6]}
    got = _edges_near(cone, 3.0, 12.0, 10.0, [[38, 60, 60], [84, 60, 60], [60, 60, 60 + 13 + 14], [110, 60, 60]])
    assert got[0] < 4.5 and got[1] < 4.5, got
    assert got[2] > 8.0 and got[3] > 8.0, got


def test_a_cylinder_on_a_slanted_axis_is_measured_along_its_own_axis():
    cyl = {"cylinder": [20, 20, 20, 100, 100, 100, 8]}
    got = _edges_near(cyl, 3.0, 12.0, 6.0, [[60, 60, 60], [60, 60, 60 + 30], [110, 110, 110]])
    assert got[0] < 4.5 and got[1] > 8.0 and got[2] > 8.0, got


def test_the_expression_reads_negative_places_without_a_double_minus():
    expr = axis_region_expr({"cone": [-50, 0, 0, 50, 0, 0, 5, 1]}, 2.0, 10.0, 4.0)
    assert "--" not in expr and "e-" not in expr and "e+" not in expr


def _cells():
    """A 1 mm lattice of cell centres over a 40 mm cube: 5 mm cells in x < 20, 6 mm beyond."""
    g = np.arange(0.5, 40, 1.0)
    C = np.array(np.meshgrid(g, g, g, indexing="ij")).reshape(3, -1).T
    return C, np.where(C[:, 0] < 20, 5.0, 6.0)


def test_a_region_row_says_the_measured_size_and_at_only_when_it_landed():
    from meshpipeline.engineer.routes.gmsh_cfd import region_words
    C, H = _cells()
    words, landed = region_words({"box": [0, 0, 0, 15, 40, 40]}, 5.0, C, H)
    assert landed and "measured 5 mm" in words and "at 5 mm" not in words, words
    words, landed = region_words({"cone": [25, 20, 20, 38, 20, 20, 8, 3]}, 5.0, C, H)
    assert not landed and "measured 6 mm, 20% coarser than the 5 mm asked" in words, words
    words, landed = region_words({"sphere": [30, 20, 20, 5]}, 7.0, C, H)
    assert landed and "14% finer than the 7 mm asked" in words, words
    words, landed = region_words({"cylinder": [100, 0, 0, 120, 0, 0, 3]}, 5.0, C, H)
    assert not landed and "holds no cell" in words, words


def test_the_sizers_asked_words_become_the_measured_ones_in_order():
    from meshpipeline.engineer.routes.gmsh_cfd import region_rows
    C, H = _cells()
    a, b = {"box": [0, 0, 0, 15, 40, 40]}, {"box": [25, 0, 0, 40, 40, 40]}
    applied = [{"id": "C2", "op": "size", "done": True,
                "note": "every part at 4 mm; the box region at 5 mm; the box region at 5 mm"}]
    region_rows([("C2", a, 5.0), ("C2", b, 5.0)], applied, C, H)
    note = applied[0]["note"]
    assert note.startswith("every part at 4 mm; the box region measured 5 mm against the 5 mm asked"), note
    assert note.endswith("the box region measured 6 mm, 20% coarser than the 5 mm asked (median element size)"), note
    assert "region at 5 mm" not in note and applied[0]["done"] is False
