# Responsibility: The inside of an FEA solid for the Section view (Areen, 15 Dec): the tetrahedra pack small and read back
# the same; each face knows the tetrahedron across it or the drawn patch it lies on; the crinkle cut keeps whole elements
# on one side and draws the plane's own faces, which move with the plane; a gmsh solid's file carries every element's
# quality figures (the heatmap's own); too big a mesh packs nothing and the view clips the surface as before.
# Boundaries: synthetic blocks of tetrahedra, and one small real gmsh block.
# Collaborates with: meshpipeline.engines.fea_section, meshpipeline.engines.fea_view_quality.
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines import fea_section as FS


def _block(n: int = 6, size: float = 10.0):
    """A cube of n^3 cubes, each split into six tetrahedra (a conforming mesh), and its six sides as patches."""
    g = np.linspace(0.0, size, n + 1)
    X, Y, Z = np.meshgrid(g, g, g, indexing="ij")
    pts = np.stack([X.ravel(), Y.ravel(), Z.ravel()], axis=1)
    idx = np.arange((n + 1) ** 3).reshape(n + 1, n + 1, n + 1)
    tets = []
    for i in range(n):
        for j in range(n):
            for k in range(n):
                c = [idx[i + a, j + b, k + d] for a, b, d in
                     ((0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1))]
                for t in ((0, 1, 2, 6), (0, 2, 3, 6), (0, 3, 7, 6), (0, 7, 4, 6), (0, 4, 5, 6), (0, 5, 1, 6)):
                    tets.append([c[q] for q in t])
    tets = np.asarray(tets, dtype=np.int64)
    # the skin: faces used once, grouped by the side they lie on
    faces = tets[:, FS.FACES].reshape(-1, 3)
    key = np.sort(faces, axis=1)
    _u, inv, cnt = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    skin = faces[cnt[inv.reshape(-1)] == 1]
    c = pts[skin].mean(axis=1)
    patches = []
    for ax in range(3):
        for side, name in ((0.0, "lo"), (size, "hi")):
            on = np.isclose(c[:, ax], side)
            patches.append((f"Face_{ax}{name}", skin[on].tolist()))
    return pts, tets, patches


def test_the_file_reads_back_as_written_with_every_face_knowing_its_neighbour():
    pts, tets, patches = _block(4)
    vals = {"aspect_ratio": np.linspace(1, 3, len(tets)), "scaled_jacobian": np.full(len(tets), 0.7)}
    v = FS.unpack(FS.pack(pts, tets, patches, vals))
    assert v["header"]["n_tets"] == len(tets) and v["patches"] == [n for n, _p in patches]
    assert np.allclose(v["points"][v["tets"]], pts[tets])                 # the same elements, corners compacted
    assert np.allclose(v["values"]["aspect_ratio"], vals["aspect_ratio"])
    nbr = v["nbr"]
    inner = nbr >= 0
    t, f = np.nonzero(inner)
    # a face's neighbour has this element across one of its own faces
    assert all(t[i] in nbr[nbr[t[i], f[i]]] for i in range(0, len(t), 7))
    # every skin face lies on one of the six drawn sides (none on "no patch")
    assert not (nbr == -1).any()
    assert np.count_nonzero(nbr <= -2) == sum(len(p) for _n, p in patches)


def test_a_second_order_mesh_is_packed_by_its_corners():
    pts, tets, patches = _block(3)
    mid = np.concatenate([pts, pts[tets[:, :2]].mean(axis=1)])            # stand-in midside nodes, past the corners
    t10 = np.concatenate([tets, len(pts) + np.repeat(np.arange(len(tets))[:, None], 6, axis=1)], axis=1)
    v = FS.unpack(FS.pack(mid, [t10], patches))
    assert v["header"]["n_points"] == len(pts)                            # the midside nodes are left out


def test_the_cut_keeps_whole_elements_and_its_faces_move_with_the_plane():
    pts, tets, patches = _block(6)
    v = FS.unpack(FS.pack(pts, tets, patches))
    P, T, N = v["points"].astype(np.float64), v["tets"].astype(np.int64), v["nbr"]
    a = FS.crinkle(P, T, N, 0, 5.2)
    b = FS.crinkle(P, T, N, 0, 2.9)
    c = FS.crinkle(P, T, N, 0, 5.2, flip=True)
    # the plane's own faces are element faces lying within one element of it (10/6 mm), on the kept side's rim
    cen = P[T[a["cut"][:, 0]][:, list(range(4))]].mean(axis=1)[:, 0]
    assert len(a["cut"]) > 0 and np.all(np.abs(cen - 5.2) < 10 / 6)
    # whole elements: the kept ones are exactly those whose centre is at or below the plane
    centre = P[T].mean(axis=1)[:, 0]
    assert np.array_equal(a["keep"], centre <= 5.2) and np.array_equal(c["keep"], ~a["keep"])
    # the plane moves: other faces at another place (a cut across the whole block fills it: as many faces either way)
    assert set(map(tuple, a["cut"])) != set(map(tuple, b["cut"]))
    # flipped, the same faces from the other side
    assert len(c["cut"]) == len(a["cut"])
    # nothing inside is drawn: a drawn face is never between two kept elements
    other = N[a["cut"][:, 0], a["cut"][:, 1]]
    assert not a["keep"][other].any()


def test_too_big_a_mesh_packs_nothing_and_the_view_keeps_its_clip(monkeypatch, tmp_path):
    pts, tets, patches = _block(3)
    monkeypatch.setattr(FS, "MAX_SECTION_TETS", len(tets) - 1)
    assert FS.pack(pts, tets, patches) is None
    assert FS.write(tmp_path, {"points": pts, "tets": [tets], "patches": patches}) is False
    assert not (tmp_path / FS.SECTION_FILE).exists()


def test_a_gmsh_solid_ships_its_inside_with_the_heatmaps_own_figures(tmp_path):
    gmsh = pytest.importorskip("gmsh")
    from meshpipeline.engines.fea_view_quality import solid_fields
    from meshpipeline.engines.gmsh.viewer_surface import read_msh

    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("block")
        gmsh.model.occ.addBox(0, 0, 0, 20, 10, 6)
        gmsh.model.occ.synchronize()
        for s in gmsh.model.getEntities(2):
            gmsh.model.addPhysicalGroup(2, [s[1]], s[1])
        gmsh.model.addPhysicalGroup(3, [1], 1)
        gmsh.option.setNumber("Mesh.MeshSizeMax", 2.0)
        gmsh.option.setNumber("Mesh.ElementOrder", 2)
        gmsh.model.mesh.generate(3)
        gmsh.write(str(tmp_path / "mesh.msh"))
        gmsh.model.remove()
    finally:
        gmsh.finalize()
    mesh = read_msh(tmp_path, by_face=True)
    kept: dict = {}
    fields = solid_fields(mesh["points"], mesh["tets"], mesh["patches"], {}, keep=kept)
    # (each element's size rides along for "Colour by size", live run 3: it has no limit, so it is no metric)
    assert fields and set(kept["values"]) == set(fields["metrics"]) | {"size"}
    assert FS.write(tmp_path, mesh, kept["values"])
    v = FS.unpack((tmp_path / FS.SECTION_FILE).read_bytes())
    n = sum(len(b) for b in mesh["tets"])
    assert v["header"]["n_tets"] == n and set(v["values"]) == set(fields["metrics"]) | {"size"}
    assert np.allclose(v["values"]["scaled_jacobian"], kept["values"]["scaled_jacobian"])
    # a box's six faces are its patches, and every skin face is on one of them
    assert len(v["patches"]) == 6 and not (v["nbr"] == -1).any()
    cut = FS.crinkle(v["points"].astype(float), v["tets"].astype(np.int64), v["nbr"], 0, 10.0)
    assert len(cut["cut"]) > 20
