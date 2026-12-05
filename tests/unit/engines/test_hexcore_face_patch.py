# Responsibility: WALL-tmp30 in the hex core's CAD wall stage - a bare face on the wall is filled from its own surface,
# conforming to its neighbours' cells and watertight, or left bare (the file wrapped as before).
"""The bare-face patch (engines/bodyfit/bodyfit_mesh.patch_faces) on small synthetic shapes."""
from __future__ import annotations

import numpy as np
import pytest


def _edges(gmsh) -> tuple[int, int, int]:
    """(triangles, edges used once, edges used more than twice) over the whole 2D mesh."""
    T = np.vstack([np.asarray(gmsh.model.mesh.getElementsByType(2, s)[1], np.int64).reshape(-1, 3)
                   for _d, s in gmsh.model.getEntities(2)])
    E = np.sort(np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
    _u, c = np.unique(E, axis=0, return_counts=True)
    return len(T), int((c == 1).sum()), int((c > 2).sum())


def _model(gmsh, shape: str) -> list[int]:
    """A cylinder or a cone (its side face periodic, the cone's closed in a tip), meshed; its side face's tag."""
    gmsh.model.add("t")
    if shape == "cylinder":
        v = gmsh.model.occ.addCylinder(0, 0, 0, 0, 0, 30, 8)
    else:
        v = gmsh.model.occ.addCone(0, 0, 0, 0, 0, 30, 8, 0)
    gmsh.model.occ.synchronize()
    gmsh.option.setNumber("Mesh.MeshSizeMax", 2.0)
    gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 24 if shape == "cylinder" else 0)
    gmsh.model.mesh.generate(2)
    faces = sorted(abs(int(t)) for _d, t in gmsh.model.getBoundary([(3, v)], oriented=False))
    return [s for s in faces if gmsh.model.getType(2, s) != "Plane"]


@pytest.mark.parametrize("shape,bare_seam", [("cylinder", False), ("cylinder", True), ("cone", False)])
def test_a_bare_periodic_face_is_filled_conforming_and_watertight(shape, bare_seam):
    import gmsh

    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    BM._start(gmsh, 1)
    try:
        side = _model(gmsh, shape)
        assert len(side) == 1
        s = side[0]
        n_before, open_before, nm_before = _edges(gmsh)
        assert open_before == 0 and nm_before == 0
        kept = {f: np.asarray(gmsh.model.mesh.getElementsByType(2, f)[1]).copy()
                for _d, f in gmsh.model.getEntities(2) if f != s}
        gmsh.model.mesh.clear([(2, s)])
        if bare_seam:
            # the face's seam with no cells as well (only the bare face borders it): it is given cells first
            seam = [abs(int(c)) for _d, c in gmsh.model.getBoundary([(2, s)], combined=False)]
            seam = sorted(c for c in set(seam) if seam.count(c) > 1)
            assert seam
            gmsh.model.mesh.clear([(1, c) for c in seam])
        assert BM.unmeshed_faces(gmsh) == [s]
        done, rec = BM.patch_faces(gmsh, [s], {"wall_m": 2.0 / BM.MM, "growth_rate": 0.2})
        assert done == [s] and rec["count"] == 1 and "not_patched" not in rec, rec
        n_after, open_after, nm_after = _edges(gmsh)
        assert open_after == 0 and nm_after == 0 and n_after > 0
        # every other face exactly as it was
        for f, t in kept.items():
            assert np.array_equal(np.asarray(gmsh.model.mesh.getElementsByType(2, f)[1]), t)
        # on the drawing: the patch's middles within a small share of the cell from the true surface
        gap = rec["cad_gap_mm"]
        assert gap["max"] < 0.1 and gap["p50"] <= gap["p99"] <= gap["max"]
        assert rec["triangles"] > 20 and rec["largest_mm"] > 25
        if bare_seam:
            assert rec["seeded_curves"]
        if shape == "cone":
            assert rec["poles"] == 1
        # the patch's triangles are all turned one way on the face
        X, T = BM._wall_mesh(gmsh, [s])
        nrm = np.cross(X[T[:, 1]] - X[T[:, 0]], X[T[:, 2]] - X[T[:, 0]])
        c = X[T].mean(axis=1)
        radial = c.copy()
        radial[:, 2] = 0.0
        out = np.einsum("ij,ij->i", nrm, radial)
        assert (out > 0).all() or (out < 0).all()
    finally:
        gmsh.finalize()


def test_the_same_face_gives_the_same_patch_every_time():
    import gmsh

    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    got = []
    for _ in range(2):
        BM._start(gmsh, 1)
        try:
            s = _model(gmsh, "cylinder")[0]
            gmsh.model.mesh.clear([(2, s)])
            BM.patch_faces(gmsh, [s], {"wall_m": 2.0 / BM.MM})
            X, T = BM._wall_mesh(gmsh, [s])
            got.append((T.tobytes(), np.round(X[np.unique(T)], 9).tobytes()))
        finally:
            gmsh.finalize()
    assert got[0] == got[1]


def _fake_wall(gmsh, bare_on: list[int], calls: list):
    """A wall mesh that meshes every face and leaves the faces bare_on bare, raising as gmsh does."""
    def run(g, spec, rec, wall):
        gmsh.model.mesh.generate(2)
        gmsh.model.mesh.clear([(2, s) for s in bare_on])
        calls.append(1)
        raise RuntimeError("The 1D mesh seems not to be forming a closed loop")
    return run


def test_a_bare_face_on_the_wall_is_filled_and_said_not_wrapped(monkeypatch):
    """WALL-tmp30 through the wall stage's mend: the face on the wall WALL-tmp27 kept bare is filled, the wall goes on
    as meshed, and the user is told in plain words."""
    import gmsh

    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    BM._start(gmsh, 1)
    try:
        s = _model(gmsh, "cylinder")[0]
        calls: list = []
        monkeypatch.setattr(BM, "_mesh_wall", _fake_wall(gmsh, [s], calls))
        rec: dict = {}
        ok = BM._mesh_wall_or_mend(gmsh, {"wall_m": 2.0 / BM.MM}, rec)
        bf = rec["bare_faces"]
        assert ok and bf["mended"] and bf["left"] == 0 and len(calls) == 2
        assert bf["patched"]["faces"] == [s] and bf["patched"]["count"] == 1
        assert _edges(gmsh)[1:] == (0, 0)
        words = BM.patched_words(rec)
        assert words.startswith("1 face of the drawing could not be meshed as drawn; it was filled from its own")
        assert "mm across" in words and "of the drawing" in words
        for bad in ("gmsh", "WALL-", "face " + str(s) + " ", "BSpline", "seam", "Exception"):
            assert bad not in words
    finally:
        gmsh.finalize()


def test_a_face_whose_patch_cannot_close_stays_bare_and_the_file_is_wrapped(monkeypatch):
    """A bare face with a bordering curve that lost its cells next to a meshed face cannot be patched conforming: it
    stays bare, the record says why, and the stage goes on to the wrap as before."""
    import gmsh

    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    BM._start(gmsh, 1)
    try:
        s = _model(gmsh, "cylinder")[0]
        gmsh.model.mesh.clear([(2, s)])
        # drop one of the face's rim cells by hand: the rim no longer closes against the cap
        rim = [abs(int(c)) for _d, c in gmsh.model.getBoundary([(2, s)], combined=False)]
        rim = sorted(c for c in set(rim) if rim.count(c) == 1)[0]
        et, en = gmsh.model.mesh.getElementsByType(1, rim)
        gmsh.model.mesh.removeElements(1, rim, [int(et[0])])
        done, rec = BM.patch_faces(gmsh, [s], {"wall_m": 2.0 / BM.MM})
        assert done == [] and rec["count"] == 0 and rec["not_patched"][0]["face"] == s
        assert BM.unmeshed_faces(gmsh) == [s]
        # the faces that send the part to the wrap are named: count, size, where - and the delivered wall says it
        said = BM.kept_bare_words(gmsh, [s])
        assert said.startswith("1 face of the drawing (") and "mm across, centred at (0, 0, 15) mm)" in said
        assert said.endswith("so the part's surface is wrapped instead")
        from meshpipeline.cad.alpha_wrap.words import delivered_words
        out = delivered_words({"reason": "faces", "reason_words": said})
        assert out.startswith(said + ": the mesh was built on one closed skin laid over it.")
    finally:
        gmsh.finalize()
