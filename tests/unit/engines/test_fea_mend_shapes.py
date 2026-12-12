# Responsibility: Verify LAD-fea-20 (engines/fea_mend.mend_shapes, mend_shapes_model): a valid mesh with a few stretched tetrahedra (past the aspect or dihedral limits) is reshaped where they are - nodes inside moved, nodes on the surface slid only along their CAD face, every element valid, the volume kept - and elements at a needle point of the CAD are left set aside.
# Boundaries: gmsh meshes of small boxes made here; no CAD file, no driver run.
from __future__ import annotations

import numpy as np
import pytest

gmsh = pytest.importorskip("gmsh")

from meshpipeline.engines import fea_mend as M  # noqa: E402

L = 0.02


@pytest.fixture()
def model():
    gmsh.initialize(interruptible=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("shape_test")
    gmsh.model.occ.addBox(0, 0, 0, L, L, L)
    gmsh.model.occ.synchronize()
    gmsh.option.setNumber("Mesh.MeshSizeMax", 0.004)
    gmsh.option.setNumber("Mesh.MeshSizeMin", 0.004)
    gmsh.model.mesh.generate(3)
    yield gmsh
    gmsh.finalize()


def _arrays(g):
    tags, xyz, _ = g.model.mesh.getNodes()
    xyz = np.asarray(xyz).reshape(-1, 3)
    idx = np.zeros(int(tags.max()) + 1, dtype=np.int64)
    idx[tags] = np.arange(len(tags))
    _etags, nodes = g.model.mesh.getElementsByType(4)
    return xyz, idx[np.asarray(nodes).reshape(-1, 4)], tags


def _boundary(tets, n):
    b = np.zeros(n, bool)
    b[np.unique(M._boundary_faces(tets))] = True
    return b


def _stretch_inside(xyz, tets):
    """An inside node pushed nearly onto the plane of a face of one of its elements: valid, but stretched."""
    bnd = _boundary(tets, len(xyz))
    ptr, owner = M._node_tets(tets, len(xyz))
    for v in np.flatnonzero(~bnd).tolist():
        for e in M._star(ptr, owner, v).tolist():
            t = tets[e]
            f = t[M._FACES[int(np.flatnonzero(t == v)[0])]]
            a, b, c = xyz[f]
            n = np.cross(b - a, c - a)
            n /= np.linalg.norm(n)
            for share in (0.97, 0.94, 0.9, 0.85):
                out = xyz.copy()
                out[v] -= n * float(np.dot(xyz[v] - a, n)) * share
                if (M._volumes(out, tets) > 0).all() and (M.shape_score(out, tets) < 1.0).any():
                    return out, bnd, v
    raise AssertionError("no stretched, valid placement found")


def _bottom_node(xyz, bnd):
    """A node on the face z = 0, away from its edges."""
    inside = (np.abs(xyz[:, 2]) < 1e-12) & (xyz[:, 0] > 0.3 * L) & (xyz[:, 0] < 0.7 * L) \
        & (xyz[:, 1] > 0.3 * L) & (xyz[:, 1] < 0.7 * L) & bnd
    return int(np.flatnonzero(inside)[0])


def _slide_bottom(xyz, tets, v):
    """The bottom node slid along its face toward a neighbour on it until its elements are stretched (still valid)."""
    ptr, owner = M._node_tets(tets, len(xyz))
    nb = [u for u in np.unique(tets[M._star(ptr, owner, v)].ravel()) if u != v and abs(xyz[u, 2]) < 1e-12]
    for share in (0.95, 0.9, 0.85, 0.8, 0.7):
        out = xyz.copy()
        out[v] = xyz[v] + share * (xyz[nb[0]] - xyz[v])
        s = M.shape_score(out, tets)
        if (M._volumes(out, tets) > 0).all() and (s < 1.0).any():
            return out
    raise AssertionError("no stretched, valid placement found")


def _plane(v, p):
    return np.array([p[0], p[1], 0.0])


def test_the_score_reads_the_verdicts_limits(model):
    xyz, tets, _ = _arrays(model)
    from meshpipeline.engines.fea_quality import element_measures

    m = element_measures(xyz[tets])
    s = M.shape_score(xyz, tets)
    past = (m["aspect"] > 20) | (m["min_dihedral"] < 5) | (m["max_dihedral"] > 170)
    assert np.array_equal(s < 1.0, past)
    # an inside-out element reads 0
    assert M.shape_score(xyz, tets[:1, [0, 2, 1, 3]])[0] == 0.0


def test_a_stretched_element_inside_is_reshaped(model):
    xyz, tets, _ = _arrays(model)
    bad_xyz, bnd, v = _stretch_inside(xyz, tets)
    before = M.shape_score(bad_xyz, tets)
    assert (before < 1.0).any() and (M._volumes(bad_xyz, tets) > 0).all()
    new_xyz, new_tets, rec = M.mend_shapes(bad_xyz, tets, gmsh=gmsh)
    assert rec["rule"] == M.SHAPE_RULE and rec["mended"] == rec["elements"] and rec["left"] == 0
    after = M.shape_score(new_xyz, new_tets)
    assert (after >= 1.0).all()
    assert (M._volumes(new_xyz, new_tets) > 0).all()
    # the surface never moved, the volume is kept
    assert np.array_equal(new_xyz[:len(xyz)][bnd], bad_xyz[bnd])
    assert abs(M._volumes(new_xyz, new_tets).sum() - L ** 3) < 1e-12


def test_a_surface_node_slides_along_its_face(model):
    xyz, tets, _ = _arrays(model)
    bnd = _boundary(tets, len(xyz))
    v = _bottom_node(xyz, bnd)
    bad_xyz = _slide_bottom(xyz, tets, v)
    n_bad = int((M.shape_score(bad_xyz, tets) < 1.0).sum())
    new_xyz, new_tets, rec = M.mend_shapes(bad_xyz, tets, slide=_plane)
    assert rec["moved_on_cad"] >= 1 and rec["left"] < n_bad
    assert abs(new_xyz[v, 2]) < 1e-15                       # still on its face
    assert (M._volumes(new_xyz, new_tets) > 0).all()
    assert abs(M._volumes(new_xyz, new_tets).sum() - L ** 3) < 1e-12
    assert float(M.shape_score(new_xyz, new_tets).min()) > float(M.shape_score(bad_xyz, tets).min())


def test_without_sliding_a_surface_pinned_element_is_left_and_named(model):
    xyz, tets, _ = _arrays(model)
    bnd = _boundary(tets, len(xyz))
    v = _bottom_node(xyz, bnd)
    bad_xyz = _slide_bottom(xyz, tets, v)
    new_xyz, new_tets, rec = M.mend_shapes(bad_xyz, tets, names_at=lambda pts: ["Face_5"] * len(pts))
    assert np.array_equal(new_xyz[:len(xyz)][bnd], bad_xyz[bnd])
    if rec["left"]:
        assert rec["left_places"] and rec["left_places"][0]["face"] == "Face_5"
        assert "could not be reshaped" in M.shape_words(rec)


def test_elements_at_a_needle_point_are_left_set_aside(model):
    xyz, tets, _ = _arrays(model)
    bad_xyz, _bnd, _v = _stretch_inside(xyz, tets)
    keep_out = M.shape_score(bad_xyz, tets) < 1.0
    new_xyz, new_tets, rec = M.mend_shapes(bad_xyz, tets, gmsh=gmsh, keep_out=keep_out)
    assert rec == {}
    assert np.array_equal(new_xyz, bad_xyz) and np.array_equal(new_tets, tets)


def test_keep_out_finds_the_elements_by_a_cusp(model):
    xyz, tets, _ = _arrays(model)
    cand = np.arange(len(tets))
    near = M._keep_out(xyz, tets, cand, np.array([[0.0, 0.0, 0.0]]), np.zeros((0, 3)))
    corner = (np.linalg.norm(xyz[tets], axis=2).min(axis=1) < 1e-12)
    assert near[corner].all() and not near.all()


def test_stretched_everywhere_is_not_a_local_mend(model, monkeypatch):
    xyz, tets, _ = _arrays(model)
    bad_xyz, _bnd, _v = _stretch_inside(xyz, tets)
    monkeypatch.setattr(M, "MEND_MAX_SHARE", 1e-9)
    monkeypatch.setattr(M, "SHAPE_ALWAYS_LOCAL", 0)
    new_xyz, _t, rec = M.mend_shapes(bad_xyz, tets, gmsh=gmsh)
    assert rec["widespread"] and rec["mended"] == 0
    assert np.array_equal(new_xyz, bad_xyz)
    assert M.shape_words(rec) == ""


def test_a_change_is_never_kept_when_one_worst_figure_gets_worse():
    # rows: aspect, smallest dihedral, largest dihedral (1 at the limit); columns: the elements changed
    before = np.array([[0.02, 1.5], [1.2, 0.014], [2.0, 2.0]])
    # the worst element is better (0.014 -> 0.016) but the worst aspect is worse (0.02 -> 0.016): refused
    assert not M._star_better(before, np.array([[0.016, 1.5], [1.2, 0.5], [2.0, 2.0]]))
    # better on one figure, no worse on any: kept
    assert M._star_better(before, np.array([[0.02, 1.5], [1.2, 0.5], [2.0, 2.0]]))
    # an element pushed past a limit it met before: refused
    assert not M._star_better(np.array([[1.1, 1.1], [1.2, 0.5], [2, 2]]), np.array([[0.9, 1.1], [1.2, 0.9], [2, 2]]))


def test_a_triangle_bounds_every_element_standing_on_it():
    rng = np.random.default_rng(3)
    from meshpipeline.engines.fea_quality import element_measures

    for _ in range(200):
        P = rng.normal(size=(4, 3))
        P[2] = P[0] + rng.uniform(0, 1) * (P[1] - P[0]) + rng.normal(size=3) * 0.01     # a thin triangle 0, 1, 2
        tet = P[None] if np.dot(np.cross(P[1] - P[0], P[2] - P[0]), P[3] - P[0]) > 0 else P[None][:, [0, 2, 1, 3]]
        assert element_measures(tet)["aspect"][0] >= M.tri_aspect(P[None, :3])[0] * (1 - 1e-9)


def test_elements_on_a_strip_face_are_what_the_cad_forces():
    # a strip 0.01 wide along x (nodes 0-3 on its two edges), elements 1 long standing on it
    xyz = np.array([[0, 0, 0], [1, 0, 0], [0.5, 0.01, 0], [1.5, 0.01, 0], [0.5, 0.3, 0.8], [3, 3, 3]], dtype=float)
    tets = np.array([[0, 1, 2, 4], [1, 3, 2, 4], [0, 4, 5, 1]])
    strip = {7: {0, 1, 2, 3}}
    forced = M.narrow_face_forced(xyz, tets, np.array([0, 1, 2]), strip, {7: 0.01}, 20.0)
    assert forced == {7: [0, 1, 2]}          # elements 0 and 1 stand on it, element 2 crosses it with two corners
    # the same strip wide enough for the element size is not the CAD's doing
    assert M.narrow_face_forced(xyz, tets, np.array([0, 1]), strip, {7: 0.5}, 20.0) == {}
    rec = {"rule": M.SHAPE_RULE, "elements": 3, "mended": 0, "left": 0,
           "forced": [{"face": "Face_7", "elements": 3, "width_mm": 0.01, "length_mm": 13.7, "at_mm": [0, 0, 0]}]}
    said = M.shape_words(rec)
    assert "Face_7" in said and "0.01 mm wide" in said and "set aside" in said


def test_the_model_mend_slides_on_the_cad_and_writes_back(model):
    g = model
    xyz, tets, tags = _arrays(g)
    bnd = _boundary(tets, len(xyz))
    v = _bottom_node(xyz, bnd)
    bad_xyz = _slide_bottom(xyz, tets, v)
    # the same move made on gmsh's own node, on its CAD face
    faces = [t for _d, t in g.model.getEntities(2)
             if np.allclose(g.model.getBoundingBox(2, t)[2::3], 0.0, atol=1e-6)]
    q, par = g.model.getClosestPoint(2, faces[0], bad_xyz[v].tolist())
    g.model.mesh.setNode(int(tags[v]), list(q), list(par))
    n_bad = int((M.shape_score(bad_xyz, tets) < 1.0).sum())
    recs = M.mend_shapes_model(g, [1])
    assert len(recs) == 1 and recs[0]["volume"] == 1 and recs[0]["elements"] == n_bad
    xyz2, tets2, _ = _arrays(g)
    assert (M._volumes(xyz2, tets2) > 0).all()
    assert abs(M._volumes(xyz2, tets2).sum() - L ** 3) < 1e-12
    assert int((M.shape_score(xyz2, tets2) < 1.0).sum()) < n_bad
    # the moved node is still on its face, the box's surface the same box
    assert np.allclose(xyz2[:, 2].min(), 0.0) and np.allclose(xyz2.max(axis=0), L)
    assert np.allclose(xyz2.min(axis=0), 0.0)
