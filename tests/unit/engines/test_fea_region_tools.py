"""VER-mark24: a local change on a finished solid FEA mesh changes the mesh there and nowhere else."""
import numpy as np
import pytest

gmsh = pytest.importorskip("gmsh")

from meshpipeline.engines.gmsh import fea_region_tools as RT  # noqa: E402


@pytest.fixture(scope="module")
def run_dir(tmp_path_factory):
    """A 40 x 20 x 6 mm plate with a 6 mm hole (in metres), meshed as the route does: 10-node tets, faces by tag."""
    ws = tmp_path_factory.mktemp("plate")
    gmsh.initialize(["-noenv"], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("plate")
        box = gmsh.model.occ.addBox(0, 0, 0, 0.04, 0.02, 0.006)
        hole = gmsh.model.occ.addCylinder(0.02, 0.01, -0.001, 0, 0, 0.008, 0.003)
        gmsh.model.occ.cut([(3, box)], [(3, hole)])
        gmsh.model.occ.synchronize()
        gmsh.write(str(ws / "geometry.step"))
        gmsh.model.addPhysicalGroup(3, [t for _d, t in gmsh.model.getEntities(3)], name="solid")
        gmsh.model.addPhysicalGroup(2, [t for _d, t in gmsh.model.getEntities(2)], name="free")
        gmsh.option.setNumber("Mesh.MeshSizeMax", 0.003)
        gmsh.model.mesh.generate(3)
        gmsh.model.mesh.setOrder(2)
        gmsh.write(str(ws / "mesh.msh"))
    finally:
        gmsh.finalize()
    return ws


@pytest.fixture(scope="module")
def loaded(run_dir):
    return RT.load_run(run_dir)


def _kept_identical(m0, m1, res):
    nk = len(m1.elements) - len(res.touched)
    e0 = {tuple(r) for r in np.asarray(m0.elements).tolist()}
    e1 = np.asarray(m1.elements)[:nk]
    assert all(tuple(r) in e0 for r in e1.tolist())
    i0, i1 = RT._Ix(m0), RT._Ix(m1)
    ids = np.unique(e1.ravel())
    assert np.array_equal(i0.X[i0.row[ids]], i1.X[i1.row[ids]])


def test_finer_at_a_spot_changes_only_the_area(loaded):
    mesh, cad = loaded
    spot = np.array([0.006, 0.006, 0.006])
    core = RT.region_from_ball(mesh, spot, 0.004)
    reg = RT.with_room(mesh, core, 0.001)
    before = mesh.elements.copy()
    res = RT.apply_tool(mesh, cad, "remesh_size", {"region": reg, "core": core, "size_mm": 1.0})
    assert np.array_equal(mesh.elements, before)                    # the mesh given is never changed
    assert res.ok and res.frozen_ok, res.note
    assert res.limits_after["inverted"] == 0
    assert res.limits_after["past"] <= res.limits_before["past"]
    assert res.measured["size_mm"][1] < 0.75 * res.measured["size_mm"][0]
    _kept_identical(mesh, res.mesh, res)
    assert len(res.mesh.elements) - len(res.touched) == len(mesh.elements) - res.measured["elements"][0]


def test_better_shapes_at_the_worst_cluster(loaded):
    mesh, cad = loaded
    res = RT.apply_tool(mesh, cad, "improve_quality", {})
    if res.ok:
        ws0, ws1 = res.measured["worst_shape"]
        assert ws1 > ws0
        _kept_identical(mesh, res.mesh, res)
    else:
        assert res.mesh is mesh and res.note


def test_wall_thickness_is_measured_through_the_solid(loaded):
    mesh, _cad = loaded
    reg = RT.region_from_ball(mesh, np.array([0.006, 0.006, 0.006]), 0.004)
    assert RT.wall_thickness(mesh, reg) == pytest.approx(0.006, rel=0.05)


def test_never_raises_and_says_why(loaded):
    mesh, cad = loaded
    assert not RT.apply_tool(mesh, cad, "no_such_tool", {}).ok
    assert "empty" in RT.apply_tool(mesh, cad, "remesh_size", {"region": RT.Region(frozenset())}).note
    bad = RT.apply_tool(mesh, cad, "remesh_size", {"region": "not a region", "size_mm": "x"})
    assert not bad.ok and bad.mesh is mesh
    whole = RT.apply_tool(mesh, cad, "remesh_size", {"region": RT.Region(frozenset(range(len(mesh.elements)))),
                                                     "size_mm": 1.0})
    assert not whole.ok and "whole part" in whole.note


def test_written_mesh_reads_back(loaded, tmp_path):
    mesh, cad = loaded
    RT.write_msh(mesh, cad, tmp_path / "out.msh")
    import shutil
    shutil.copy(tmp_path / "out.msh", tmp_path / "mesh.msh")
    from meshpipeline.engines.gmsh.fea_region_tools import Cad  # noqa: F401
    gmsh.initialize(["-noenv"], readConfigFiles=False) if not gmsh.isInitialized() else None
    gmsh.model.add("readback")
    gmsh.merge(str(tmp_path / "mesh.msh"))
    from meshpipeline.engines.gmsh.abaqus_deck import from_gmsh
    back = from_gmsh(gmsh, [t for _d, t in gmsh.model.getEntities(3)], by_tag=True)
    gmsh.model.remove()
    assert len(back.elements) == len(mesh.elements)
    assert sorted(back.faces) == sorted(mesh.faces)
