# Responsibility: The AI cuts its own flow mesh (Areen, 16 Dec: it must see the layers and the grading, not only numbers): a plane through the cells drawn straight on, coloured by size with its own strip, the layer top, the CAD's line, cells past the limit and the worst in view outlined; the same cut is a view the engineer and the review can ask for.
# Boundaries: a synthetic block of hexahedra given as a polyMesh's faces (no OpenFOAM); the picture set with a stub cut.
# Collaborates with: meshpipeline.engineer.cfd_cut, meshpipeline.engineer.picture_set, meshpipeline.engineer.routes.hexcore.
from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from meshpipeline.engineer import cfd_cut as CC
from meshpipeline.engineer import picture_set as PS
from meshpipeline.engineer import pictures as PIC
from meshpipeline.engineer.routes.hexcore import region_built_words


def _block(n: int = 4, h: float = 10.0) -> CC.Volume:
    """n x n x n hexahedra of h mm, as faces with owner / neighbour (inside faces first)."""
    g = np.arange(n + 1) * h
    X, Y, Z = np.meshgrid(g, g, g, indexing="ij")
    P = np.stack([X.ravel(), Y.ravel(), Z.ravel()], axis=1)

    def pid(i, j, k):
        return (i * (n + 1) + j) * (n + 1) + k

    def cid(i, j, k):
        return (i * n + j) * n + k

    inner, bound = [], []
    for i in range(n):
        for j in range(n):
            for k in range(n):
                c = cid(i, j, k)
                for ax in range(3):
                    lo = [i, j, k]
                    hi = [i, j, k]
                    hi[ax] += 1
                    o1, o2 = [a for a in range(3) if a != ax]

                    def quad(base):
                        q = []
                        for du, dv in ((0, 0), (1, 0), (1, 1), (0, 1)):
                            v = list(base)
                            v[o1] += du
                            v[o2] += dv
                            q.append(pid(*v))
                        return q
                    if hi[ax] < n:
                        nb = list(lo)
                        nb[ax] += 1
                        inner.append((quad(hi), c, cid(*nb)))
                    else:
                        bound.append((quad(hi), c))
                    if lo[ax] == 0:
                        bound.append((quad(lo), c))
    faces = [f for f, _o, _n in inner] + [f for f, _o in bound]
    owner = np.array([o for _f, o, _n in inner] + [o for _f, o in bound])
    neighbour = np.array([nb for _f, _o, nb in inner])
    flat = np.concatenate(faces)
    off = np.r_[0, np.cumsum([len(f) for f in faces])]
    nc = n ** 3
    return CC.Volume(P=P.astype(float), flat=flat, off=off, owner=owner, neighbour=neighbour,
                     size=np.full(nc, h), layer=np.zeros(nc, bool), cell_no=np.zeros(nc), face_no=np.zeros(len(neighbour)))


def _scene(h: float = 10.0, n: int = 4):
    # the part: a square plate in the middle of the block (two triangles at z = 20 mm), its line on any x cut
    L = n * h
    X = np.array([[0.0, 0.0, 20.0], [L, 0.0, 20.0], [L, L, 20.0], [0.0, L, 20.0]])
    T = np.array([[0, 1, 2], [0, 2, 3]])
    return SimpleNamespace(box=[0.0, 0.0, 0.0, L, L, L], diag=float(np.sqrt(3) * L), X=X, T=T, path="scene.json")


def _has(img, colour) -> int:
    return int(np.all(img == np.asarray(colour, np.uint8), axis=2).sum())


def test_a_cut_draws_every_cell_the_plane_crosses_with_its_scale_and_the_cad_line():
    vol, sc = _block(), _scene()
    img, info = CC.cut_image(sc, vol, axis="x", at_mm=15.0, centre_mm=[15, 20, 20], radius_mm=25)
    assert info["cells_cut"] == 16                          # the plane x = 15 crosses one slab of 4 x 4 cells
    assert info["cut"]["axis"] == "x" and info["size_mm"] == {"min": 10.0, "max": 10.1}
    assert _has(img, CC.CAD_LINE) > 50                      # the part's line across the cut
    assert "cad_line" in info                               # drawn from the light tessellation, and said
    # the cells' size colour fills the window (not the background)
    assert _has(img, PIC.BG) < img.shape[0] * img.shape[1] * 0.2


def test_the_layer_top_and_the_cells_past_the_limit_are_drawn():
    vol, sc = _block(), _scene()
    bottom = np.array([(i * 4 + j) * 4 + 0 for i in range(4) for j in range(4)])     # the k = 0 row: layer cells
    vol.layer[bottom] = True
    vol.cell_no[:] = 30.0
    vol.cell_no[(1 * 4 + 2) * 4 + 3] = 75.0                                       # one cell past 70
    img, info = CC.cut_image(sc, vol, axis="x", at_mm=15.0, centre_mm=[15, 20, 20], radius_mm=25)
    assert info["layer_cells_cut"] == 4
    assert _has(img, CC.LAYER_TOP) > 50
    assert info["past_limit"] == {"limit_deg": 70.0, "cells": 1}
    assert info["outlined"][0]["worst_in_view_deg"] == 75.0
    assert _has(img, PIC.ELEMENT_OUTLINE[1]) > 20
    # with the user's own limit of 80 nothing is past it
    _img, info = CC.cut_image(sc, vol, axis="x", at_mm=15.0, limit_deg=80)
    assert info["past_limit"]["cells"] == 0


def test_a_plane_outside_the_window_cuts_nothing_and_says_so():
    vol, sc = _block(), _scene()
    _img, info = CC.cut_image(sc, vol, axis="z", at_mm=500.0)
    assert info["note"].startswith("the plane cuts no cell")


def test_segments_are_cut_to_the_window():
    a = np.array([[-10.0, 0, 5.0], [2.0, 0, 2.0], [50.0, 0, 50.0]])
    b = np.array([[10.0, 0, 5.0], [3.0, 0, 3.0], [60.0, 0, 60.0]])
    p, q = CC._clip(a, b, [0, 2], np.array([0.0, 0.0]), np.array([8.0, 8.0]))
    assert len(p) == 2                                       # the third lies wholly outside
    assert np.allclose(p[0], [0, 0, 5]) and np.allclose(q[0], [8, 0, 5])


def test_a_cut_is_a_view_the_engineer_and_the_review_can_ask_for():
    sc = _scene()
    items, unknown = PS.resolve(sc, None, [{"why": "layers at the trailing edge",
                                            "cut": {"axis": "y", "at_mm": 100, "centre_mm": [100, 100, 0],
                                                    "radius_mm": 3}}], [], None)
    assert not unknown and items == [{"kind": "cut", "why": "layers at the trailing edge",
                                      "cut": {"axis": "y", "at_mm": 100, "centre_mm": [100, 100, 0], "radius_mm": 3}}]
    # on a mesh with no cutter (FEA) the view is said not drawn, with the way to ask
    _sheet, caps, singles = PS.draw(sc, None, items)
    assert "look_picture with a section" in caps[0]["not_drawn"] and not singles
    seen = {}

    def cut(params, *, width, height):
        seen.update(params)
        return np.tile(PIC.BG, (height, width, 1)), {"cells_cut": 7, "how": "cells cut by the plane"}
    _sheet, caps, singles = PS.draw(sc, None, items, cut=cut)
    assert seen["radius_mm"] == 3 and len(singles) == 1
    assert caps[0]["kind"] == "cut" and caps[0]["cells_cut"] == 7


def test_a_few_coarser_cells_never_read_zero_percent():
    reg = {"asked_mm": 20.0, "built": {"max": 21.7, "count": 158684}, "over_asked_pct": 0.0, "over_asked_cells": 3}
    assert "<0.01% of its 158,684 cells coarser than asked" in region_built_words(reg)
    reg = {"asked_mm": 20.0, "built": {"max": 16.3, "count": 123049}, "over_asked_pct": 0.0, "over_asked_cells": 0}
    assert " 0% of its 123,049 cells coarser" in region_built_words(reg)
