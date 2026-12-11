# Responsibility: Pin VER-mark31 (10 Dec): a local change along an edge of a solid FEA mesh is bands parallel to that edge - the edge an area runs along is found, the bands are planned before the tool runs, and the mesh changes there only, finest at the edge.
# Boundaries: one wedge plate meshed in-process by gmsh (10-node tets, metres); the tool's own checks are trusted for limits and read back here for the frozen elements.
from __future__ import annotations

import numpy as np
import pytest

gmsh = pytest.importorskip("gmsh")

from meshpipeline.engines.gmsh import fea_region_tools as RT  # noqa: E402


@pytest.fixture(scope="module")
def loaded(tmp_path_factory):
    """A wedge plate 20 mm long and 32 mm wide, 2 mm thick at x = 0 and 6 mm at x = 20 (metres), meshed at 1.6 mm:
    just over one element through its thin end."""
    ws = tmp_path_factory.mktemp("wedge")
    gmsh.initialize(["-noenv"], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("wedge")
        occ = gmsh.model.occ
        pts = [occ.addPoint(x, y, 0.0) for x, y in ((0, 0), (0.02, 0), (0.02, 0.006), (0, 0.002))]
        loop = occ.addCurveLoop([occ.addLine(pts[i], pts[(i + 1) % 4]) for i in range(4)])
        occ.extrude([(2, occ.addPlaneSurface([loop]))], 0, 0, 0.032)
        occ.synchronize()
        gmsh.write(str(ws / "geometry.step"))
        # mesh the STEP file itself, as the route does: the mesh's faces numbered as the file numbers them
        gmsh.clear()
        gmsh.model.add("wedge")
        gmsh.model.occ.importShapes(str(ws / "geometry.step"))
        gmsh.model.occ.synchronize()
        gmsh.model.addPhysicalGroup(3, [t for _d, t in gmsh.model.getEntities(3)], name="solid")
        gmsh.model.addPhysicalGroup(2, [t for _d, t in gmsh.model.getEntities(2)], name="free")
        gmsh.option.setNumber("Mesh.MeshSizeMax", 0.0016)
        gmsh.option.setNumber("Mesh.MeshSizeMin", 0.0016)
        gmsh.model.mesh.generate(3)
        gmsh.model.mesh.setOrder(2)
        gmsh.write(str(ws / "mesh.msh"))
    finally:
        gmsh.finalize()
    return RT.load_run(ws)


def _near_thin_end(mesh, x_max: float, z_max: float = 1.0):
    ix = RT._Ix(mesh)
    mid = ix.X[ix.C].mean(axis=1)
    return RT.Region(frozenset(np.flatnonzero((mid[:, 0] <= x_max) & (mid[:, 2] <= z_max)).tolist()))


def test_an_area_along_the_thin_end_runs_along_its_edge_and_a_spot_runs_along_none(loaded):
    mesh, _cad = loaded
    edge = RT.edge_of(mesh, _near_thin_end(mesh, 0.003))
    assert edge is not None and not edge["stretch"]
    assert edge["whole_m"] == pytest.approx(0.032, rel=0.02) and edge["length_m"] == pytest.approx(0.032, rel=0.08)
    assert 0.0015 <= edge["reach_m"] <= 0.006
    # the segments lie on the thin end (x = 0), along z
    assert np.abs(edge["a"][:, 0]).max() < 1e-9 and np.ptp(np.r_[edge["a"][:, 2], edge["b"][:, 2]]) > 0.028
    # a ball in the middle of the broad face touches no edge; a ball at the edge is as wide as it is long
    assert RT.edge_of(mesh, RT.region_from_ball(mesh, (0.012, 0.0, 0.016), 0.003)) is None
    assert RT.edge_of(mesh, RT.region_from_ball(mesh, (0.0, 0.0, 0.016), 0.006)) is None


def test_an_area_along_part_of_the_edge_is_held_to_that_stretch(loaded):
    mesh, _cad = loaded
    edge = RT.edge_of(mesh, _near_thin_end(mesh, 0.002, z_max=0.012))
    assert edge is not None and edge["stretch"]
    assert 0.009 <= edge["length_m"] < 0.016
    assert max(edge["a"][:, 2].max(), edge["b"][:, 2].max()) <= 0.017


def test_the_bands_are_known_before_the_tool_runs(loaded):
    mesh, _cad = loaded
    area = _near_thin_end(mesh, 0.004)
    p = RT.plan_edge_band(mesh, {"region": area, "n": 2})
    assert not isinstance(p, str)
    reaches, sizes = [r for r, _ in p["bands"]], [s for _, s in p["bands"]]
    assert reaches == sorted(reaches) and len(p["bands"]) >= 1
    assert sizes[0] == min(sizes) and sizes[0] <= 1.0e-3 * 1.3                   # two through the 2 mm end
    assert 0 < p["share"] < 0.6 and p["est_added"] > 0 and p["layers"] < 2
    assert set(p["core"].elements) <= set(p["band"].elements) <= set(p["region"].elements)
    # the size wanted grows with the distance from the edge and never steps down going in
    x = np.linspace(0.0, 0.015, 30)
    want = p["law"](np.c_[x, np.zeros(30), np.full(30, 0.016)])
    assert want[0] == pytest.approx(sizes[0]) and (np.diff(want) >= -1e-12).all()
    # a size asked: one band at that size out to the reach given
    q = RT.plan_edge_band(mesh, {"region": area, "size_mm": 0.8, "reach_mm": 3.0})
    assert q["bands"] == [(pytest.approx(3e-3), pytest.approx(0.8e-3))]
    assert isinstance(RT.plan_edge_band(mesh, {"region": RT.region_from_ball(mesh, (0.012, 0.0, 0.016), 0.003)}), str)


def test_the_tool_makes_the_bands_and_changes_nothing_else(loaded):
    mesh, cad = loaded
    area = _near_thin_end(mesh, 0.004)
    before = mesh.elements.copy()
    res = RT.apply_tool(mesh, cad, "edge_band", {"region": area, "n": 2})
    assert np.array_equal(mesh.elements, before)
    assert res.ok and res.frozen_ok, res.note
    assert res.limits_after["inverted"] == 0 and res.limits_after["past"] <= res.limits_before["past"]
    had, has = res.measured["layers"]
    assert has is not None and has > had + 0.3, res.note
    # every kept element is one of the old ones, its nodes where they were
    nk = len(res.mesh.elements) - len(res.touched)
    old = {tuple(r) for r in np.asarray(mesh.elements).tolist()}
    assert all(tuple(r) in old for r in np.asarray(res.mesh.elements)[:nk].tolist())
    # finest at the edge, coarser farther in: the new surface triangles' size by their distance from the thin end
    ix = RT._Ix(res.mesh)
    tri = ix.X[ix.T]
    size = (np.linalg.norm(tri[:, 0] - tri[:, 1], axis=1) + np.linalg.norm(tri[:, 1] - tri[:, 2], axis=1)
            + np.linalg.norm(tri[:, 2] - tri[:, 0], axis=1)) / 3
    x = tri[:, :, 0].mean(axis=1)
    at_edge, farther, far = (float(np.median(size[(x >= lo) & (x < hi)])) for lo, hi in
                             ((0.0, 0.0015), (0.004, 0.008), (0.012, 0.02)))
    assert at_edge < 0.8 * far and at_edge <= farther <= far * 1.05, (at_edge, farther, far)
    assert "band" in res.note and "Face_" in res.note


def test_an_area_along_no_edge_is_told_and_nothing_changes(loaded):
    mesh, cad = loaded
    res = RT.apply_tool(mesh, cad, "edge_band", {"region": RT.region_from_ball(mesh, (0.012, 0.0, 0.016), 0.003)})
    assert not res.ok and res.mesh is mesh and "no edge" in res.note
