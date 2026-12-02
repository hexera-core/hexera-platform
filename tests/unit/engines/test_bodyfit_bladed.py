# Responsibility: Verify hex core on parts made of several solids (a hub and its blades): the narrowest width read on the wall the fused body keeps (PLAN-cfd-9), and the wall guard that meshes again a face whose triangles come out far over the size asked there (PLAN-cfd-11).
# Boundaries: pure functions, small triangle sets and small gmsh models only; no mesher run of a case.
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import staging as S


def _box(lo, hi, n: int = 6) -> np.ndarray:
    """A closed box as triangles (each face an n x n grid, normals out), metres."""
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    out = []
    g = np.linspace(0.0, 1.0, n + 1)
    for ax in range(3):
        u, v = [a for a in range(3) if a != ax]
        for side, sgn in ((lo[ax], -1.0), (hi[ax], 1.0)):
            for i in range(n):
                for j in range(n):
                    def pt(a, b, _u=u, _v=v, _ax=ax, _side=side):
                        p = np.zeros(3)
                        p[_ax] = _side
                        p[_u] = lo[_u] + a * (hi[_u] - lo[_u])
                        p[_v] = lo[_v] + b * (hi[_v] - lo[_v])
                        return p
                    a0, a1, b0, b1 = g[i], g[i + 1], g[j], g[j + 1]
                    q = [pt(a0, b0), pt(a1, b0), pt(a1, b1), pt(a0, b1)]
                    for t in ((q[0], q[1], q[2]), (q[0], q[2], q[3])):
                        nrm = np.cross(t[1] - t[0], t[2] - t[0])
                        out.append(t if float(nrm[ax]) * sgn > 0 else (t[0], t[2], t[1]))
    return np.asarray(out, float)


def test_one_solid_reads_its_thickness_as_before():
    plate = _box([0, 0, 0], [0.1, 0.004, 0.1])
    w = S.narrowest_width(plate, samples=800)
    assert w == pytest.approx(0.004, rel=0.05)


def test_a_blade_sunk_into_its_hub_reads_the_blade_not_the_overlap():
    """The 6-blade impeller of 1 Dec: hub and blades are separate solids passing into each other; the chords between a
    blade face inside the hub and the hub's face read micrometres and set the wall cell. Only the fused wall counts."""
    hub = _box([0, 0, 0], [0.1, 0.1, 0.1])
    # a 10 mm root pad sunk 0.2 mm into the hub's face over the whole face (the overlap is a quarter of the area)
    blade = _box([0.0, 0.0, 0.0998], [0.1, 0.1, 0.1098])
    both = np.vstack([hub, blade])
    w = S.narrowest_width(both, samples=3000)
    assert w is not None and w > 0.008


def test_two_solids_face_to_face_are_a_contact_not_a_gap():
    """A blade drawn on the hub's face (touching, a few micrometres apart as the tessellations fall): no width there."""
    hub = _box([0, 0, 0], [0.1, 0.1, 0.1])
    blade = _box([0.0, 0.0, 0.100003], [0.1, 0.1, 0.110003])
    w = S.narrowest_width(np.vstack([hub, blade]), samples=3000)
    assert w is not None and w > 0.008


def test_a_real_gap_between_two_solids_still_counts():
    a = _box([0, 0, 0], [0.1, 0.1, 0.1])
    b = _box([0.103, 0, 0], [0.2, 0.1, 0.1])                    # 3 mm apart: the flow goes through
    w = S.narrowest_width(np.vstack([a, b]), samples=4000)
    assert w is not None and w == pytest.approx(0.003, rel=0.1)


def test_solids_are_told_apart_and_turned_outward():
    a = _box([0, 0, 0], [1, 1, 1], n=1)
    b = _box([2, 0, 0], [3, 1, 1], n=1)[:, ::-1]                  # wound inward
    t = np.vstack([a, b])
    comp = S.solid_of(t)
    assert len(set(comp[:12].tolist())) == 1 and len(set(comp[12:].tolist())) == 1 and comp[0] != comp[12]
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    out = n * S.outward_signs(t, n, comp)[:, None]
    c = t.mean(axis=1)
    centre = np.where(comp[:, None] == comp[0], [0.5, 0.5, 0.5], [2.5, 0.5, 0.5])
    assert (np.einsum("ij,ij->i", out, c - centre) > 0).all()


def _gmsh_box(dx: float, dy: float, dz: float, h: float, forced: int | None):
    """A box meshed on its faces at `h` (mm), its longest curve forced to `forced` nodes (a curve meshed with its end
    points alone, as the impeller's hub strips were); returns (gmsh, generate)."""
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize(interruptible=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("guard")
    gmsh.model.occ.addBox(0, 0, 0, dx, dy, dz)
    gmsh.model.occ.synchronize()
    gmsh.option.setNumber("Mesh.MeshSizeMax", h)
    gmsh.option.setNumber("Mesh.Algorithm", 6)
    if forced:
        curves = [c for _, c in gmsh.model.getEntities(1)]
        longest = max(curves, key=lambda c: gmsh.model.occ.getMass(1, c))
        gmsh.model.mesh.setTransfiniteCurve(longest, forced)

    def generate():
        gmsh.model.mesh.generate(2)
    generate()
    return gmsh, generate


def test_the_wall_guard_meshes_again_a_face_fanned_from_its_outline():
    from meshpipeline.engines.bodyfit import wall_guard as WG
    gmsh, generate = _gmsh_box(65.0, 5.0, 20.0, 5.0, forced=2)
    try:
        rec: dict = {}
        WG.guard_wall(gmsh, {"wall_m": 0.005}, rec, None, generate)
        g = rec["wall_guard"]
        assert g["rule"] == WG.RULE and g["faces_over"] == 2 and g["triangles_over"] > 0
        assert g["triangles_over_after"] == 0 and g["faces_left"] == 0 and g["curves_cut"] == 1
        # the wall as now meshed: no triangle over twice the size asked
        bad, n, _a, _all = WG.over_faces(gmsh, None, 5.0)
        assert n == 0 and not bad
    finally:
        gmsh.finalize()


def test_the_wall_guard_leaves_a_sound_wall_and_a_narrow_strip_alone():
    from meshpipeline.engines.bodyfit import wall_guard as WG
    gmsh, generate = _gmsh_box(65.0, 0.8, 20.0, 5.0, forced=None)     # a strip 0.8 mm wide: short triangles along it
    try:
        rec: dict = {}
        WG.guard_wall(gmsh, {"wall_m": 0.005}, rec, None, generate)
        assert rec["wall_guard"]["faces_over"] == 0 and "rounds" not in rec["wall_guard"]
    finally:
        gmsh.finalize()


def test_the_guard_judges_against_the_size_asked_at_the_spot():
    """Near a sharp edge the field asks for a quarter of the wall cell: a triangle of 1.5 wall cells there is over,
    the same triangle out on the face is not - and nowhere is a triangle past 2 wall cells let by."""
    gmsh = pytest.importorskip("gmsh")
    from meshpipeline.engines.bodyfit import wall_guard as WG
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("asked")
        gmsh.model.occ.addBox(0, 0, 0, 100.0, 50.0, 50.0)
        gmsh.model.occ.synchronize()
        edge = min((c for _, c in gmsh.model.getEntities(1)),
                   key=lambda c: float(np.linalg.norm(gmsh.model.occ.getCenterOfMass(1, c))))
        F = gmsh.model.mesh.field
        d = F.add("Distance")
        F.setNumbers(d, "CurvesList", [edge])
        th = F.add("Threshold")
        F.setNumber(th, "InField", d)
        F.setNumber(th, "SizeMin", 1.25)
        F.setNumber(th, "SizeMax", 5.0)
        F.setNumber(th, "DistMin", 1.25)
        F.setNumber(th, "DistMax", 26.25)
        m = F.add("Min")
        F.setNumbers(m, "FieldsList", [th])
        F.setAsBackgroundMesh(m)
        gmsh.option.setNumber("Mesh.MeshSizeMax", 5.0)
        gmsh.model.mesh.generate(1)
        assert WG.background_field(gmsh) == m
        Pt = np.asarray(gmsh.model.getValue(1, edge, [0.5]), float).reshape(1, 3)
        far = np.array([[100.0, 50.0, 50.0]])
        a = WG.asked_sizes(gmsh, np.vstack([Pt, far]), 5.0)
        assert a[0] == pytest.approx(1.25, rel=1e-3) and a[1] == pytest.approx(5.0)
        X = np.array([[0, 0, 0], [7.5, 0, 0], [3.0, 2.0, 0]], float)
        T = np.array([[0, 1, 2]])
        assert WG.over_triangles(X, T, a[0]).tolist() == [True]
        assert WG.over_triangles(X, T, a[1]).tolist() == [False]
        # where the field asks for more than the wall cell, the wall cell holds: never past 2 wall cells
        assert WG.asked_sizes(gmsh, far, 3.0)[0] == pytest.approx(3.0)
    finally:
        gmsh.finalize()


def test_over_triangles_flags_long_and_sliver_triangles_only():
    from meshpipeline.engines.bodyfit import wall_guard as WG
    X = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [12, 0, 0], [6, 0.2, 0], [1.8, 0.05, 0], [0.5, 0.01, 0]], float)
    # a sound triangle; one 12 wall cells long; a long sliver (1.8 cells, 60 times its height); a short sliver (one
    # cell long, on a narrow strip) - only the long ones are over
    T = np.array([[0, 1, 2], [0, 3, 4], [0, 1, 5], [0, 1, 6]])
    m = WG.over_triangles(X, T, 1.0)
    assert m.tolist() == [False, True, True, False]
