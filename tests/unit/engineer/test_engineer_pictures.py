# Responsibility: Whole-part pictures of a fine mesh stay readable (the propeller record, 16 Dec: b1-b3 and L3 were solid
# grey - every element's edges drawn at one or two pixels hid the size colours and the highlighted faces).
# Boundaries: a synthetic plate meshed at 0.5 mm with a 0.1 mm band at one end; no gmsh, no model.
# Collaborates with: meshpipeline.engineer.pictures, meshpipeline.engineer.scene.view_basis.
from __future__ import annotations

import io
from types import SimpleNamespace

import numpy as np

from meshpipeline.engineer import pictures as PIC
from meshpipeline.engineer.scene import view_basis


def _grid(xs, ys, z, tag, flip=False):
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    P = np.stack([X.ravel(), Y.ravel(), np.full(X.size, z)], axis=1)
    nx, ny = len(xs), len(ys)
    i, j = np.meshgrid(np.arange(nx - 1), np.arange(ny - 1), indexing="ij")
    a = (i * ny + j).ravel()
    b, c, d = a + ny, a + ny + 1, a + 1
    T = np.concatenate([np.stack([a, b, c], 1), np.stack([a, c, d], 1)])
    if flip:
        T = T[:, ::-1]
    return P, T, np.full(len(T), tag)


def _side(p0, u, v, nu, nv, tag):
    s, t = np.meshgrid(np.linspace(0, 1, nu + 1), np.linspace(0, 1, nv + 1), indexing="ij")
    P = p0 + s.ravel()[:, None] * u + t.ravel()[:, None] * v
    i, j = np.meshgrid(np.arange(nu), np.arange(nv), indexing="ij")
    a = (i * (nv + 1) + j).ravel()
    b, c, d = a + nv + 1, a + nv + 2, a + 1
    T = np.concatenate([np.stack([a, b, c], 1), np.stack([a, c, d], 1)])
    return P, T, np.full(len(T), tag)


def _fine_plate():
    """A 200 x 100 x 4 mm plate: top F1 and bottom F2 at 0.5 mm with a 0.1 mm band along x = 0 (5 mm wide), the
    sides F3-F6 at 0.5 mm. The scene: one part, six faces, the plate's twelve edges."""
    xs = np.concatenate([np.arange(0.0, 5.0, 0.1), np.arange(5.0, 200.0 + 1e-9, 0.5)])
    ys = np.arange(0.0, 100.0 + 1e-9, 0.5)
    pieces = [_grid(xs, ys, 4.0, 1), _grid(xs, ys, 0.0, 2, flip=True),
              _side(np.array([0.0, 0, 0]), np.array([0.0, 100, 0]), np.array([0.0, 0, 4]), 200, 8, 3),
              _side(np.array([200.0, 0, 0]), np.array([0.0, 100, 0]), np.array([0.0, 0, 4]), 200, 8, 4),
              _side(np.array([0.0, 0, 0]), np.array([200.0, 0, 0]), np.array([0.0, 0, 4]), 400, 8, 5),
              _side(np.array([0.0, 100, 0]), np.array([200.0, 0, 0]), np.array([0.0, 0, 4]), 400, 8, 6)]
    Xs, Ts, Fs, off = [], [], [], 0
    for P, T, F in pieces:
        Xs.append(P)
        Ts.append(T + off)
        Fs.append(F)
        off += len(P)
    mesh = SimpleNamespace(MX=np.concatenate(Xs), MT=np.concatenate(Ts), MF=np.concatenate(Fs))
    c = np.array([[0, 0, 0], [200, 0, 0], [200, 100, 0], [0, 100, 0]], float)
    corners = np.concatenate([c, c + [0, 0, 4]])
    L, Lc = [], []
    for k, (a, b) in enumerate([(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4),
                                (0, 4), (1, 5), (2, 6), (3, 7)], start=1):
        L += [corners[a], corners[b]]
        Lc += [k, k]
    box = [0.0, 0.0, 0.0, 200.0, 100.0, 4.0]
    scene = SimpleNamespace(
        facts={"faces": [{"tag": t, "parts": ["P1"]} for t in range(1, 7)],
               "parts": [{"id": "P1", "faces": [f"F{t}" for t in range(1, 7)]}], "edges": []},
        L=np.asarray(L, float), Lc=np.asarray(Lc), X=mesh.MX, T=mesh.MT, F=mesh.MF, box=box,
        diag=float(np.linalg.norm([200, 100, 4])))
    return scene, mesh


def _pixels(png: bytes) -> np.ndarray:
    from PIL import Image
    return np.asarray(Image.open(io.BytesIO(png)).convert("RGB")).astype(int)


def test_a_whole_part_picture_of_a_fine_mesh_shows_the_size_colours_not_grey_lines():
    scene, mesh = _fine_plate()
    png, info = PIC.render(scene, view_basis(None, scene.box), mesh=mesh, label="parts")
    img = _pixels(png)
    main = img[:720, :960]
    part = np.abs(main - PIC.BG.astype(int)).sum(axis=2) > 30          # not the background
    assert part.mean() > 0.15, part.mean()
    px = main[part]
    grey = (px.max(axis=1) - px.min(axis=1)) < 25
    assert grey.mean() < 0.2, f"{grey.mean():.0%} of the part is grey"     # the old picture: nearly all of it
    assert "colours show the sizes" in info["edges"]


def test_highlighted_faces_show_at_any_zoom_and_one_out_of_sight_is_said():
    scene, mesh = _fine_plate()
    basis = view_basis(None, scene.box)
    png, info = PIC.render(scene, basis, mesh=mesh, highlight=["F5", "F3"], label="parts", zoom=False)
    img = _pixels(png)
    red = (np.abs(img - PIC.EDGE_HIGHLIGHT.astype(int)).sum(axis=2) < 40)
    assert red.sum() > 200, red.sum()                                  # the 4 mm side face's outline
    assert info["highlights_shown"] == ["F5"] and "F5" in info["labels_shown"]
    # the end face at x = 0 faces away from the default view: said, so the camera can be turned
    assert info.get("highlights_hidden") == ["F3"] and "turn the camera" in info["highlights_note"]


def test_the_finest_places_are_shown_zoomed_beside_the_whole_view():
    scene, mesh = _fine_plate()
    png, info = PIC.render(scene, view_basis(None, scene.box), mesh=mesh, label="parts")
    img = _pixels(png)
    assert img.shape[1] == 960 + PIC.INSET_W
    views = info["zoomed_views"]
    assert 1 <= len(views) <= PIC.INSETS
    assert views[0]["at_mm"][0] < 6.0 and views[0]["elements_mm"] < 0.45     # the band at x = 0 (0.1 x 0.5 mm; 0.57 elsewhere)
    tile = img[4:PIC.INSET_H - 4, 964:960 + PIC.INSET_W - 4]
    lines = (np.abs(tile - PIC.LINE.astype(int)).sum(axis=2) < 20).mean()
    assert 0.01 < lines < 0.5, lines                                   # the close-up draws its element edges
    # a coarse mesh needs none
    coarse = SimpleNamespace(MX=mesh.MX[:0], MT=mesh.MT[:0], MF=mesh.MF[:0])
    _png, info2 = PIC.render(scene, view_basis(None, scene.box), mesh=coarse, label="parts")
    assert "zoomed_views" not in info2
