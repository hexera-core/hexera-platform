"""SHMESH-150: faces on one surface made one face before a shell is meshed."""
from __future__ import annotations

import math

import pytest

gmsh = pytest.importorskip("gmsh")
pytest.importorskip("OCP")

from meshpipeline.engines.gmsh import shell_join as SJ  # noqa: E402


def _write(path, build):
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        build(gmsh.model.occ)
        gmsh.model.occ.synchronize()
        n = len(gmsh.model.getEntities(2))
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    return n


def test_a_plate_cut_in_three_with_a_sliver_is_one_face(tmp_path):
    def build(occ):
        a = occ.addRectangle(0, 0, 0, 50, 40)
        b = occ.addRectangle(50, 0, 0, 1, 40)        # a 1 mm sliver
        c = occ.addRectangle(51, 0, 0, 30, 40)
        occ.fragment([(2, a)], [(2, b), (2, c)])

    n = _write(tmp_path / "in.brep", build)
    assert n == 3
    own, rec = SJ.merge_same_surface(tmp_path / "in.brep", ["big", "sliver", "mid"], tmp_path / "out.brep")
    assert rec["faces"] == [3, 1] and rec["merged"] == 2
    assert own == ["big"]


def test_faces_on_other_surfaces_stay_apart(tmp_path):
    def build(occ):
        a = occ.addRectangle(0, 0, 0, 50, 40)
        cyl = occ.addCylinder(0, 0, -30, 0, 0, 30, 20, angle=math.pi)
        occ.synchronize()
        lat = [s for _d, s in gmsh.model.getBoundary([(3, cyl)], oriented=False)
               if gmsh.model.getType(2, s) == "Cylinder"]
        occ.remove([(3, cyl)])
        occ.remove([(2, s) for _d, s in occ.getEntities(2) if s not in lat and s != a], recursive=True)

    _write(tmp_path / "in.brep", build)
    own, rec = SJ.merge_same_surface(tmp_path / "in.brep", ["plate", "wall"], tmp_path / "out.brep")
    assert own is None and rec["merged"] == 0
