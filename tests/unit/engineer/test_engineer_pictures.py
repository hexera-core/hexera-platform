# Responsibility: Whole-part pictures of a fine mesh stay readable (the propeller record, 16 Dec: b1-b3 and L3 were solid
# grey - every element's edges drawn at one or two pixels hid the size colours and the highlighted faces).
# Boundaries: a synthetic plate meshed at 0.5 mm with a 0.1 mm band at one end; no gmsh, no model.
# Collaborates with: meshpipeline.engineer.pictures, meshpipeline.engineer.picture_set, meshpipeline.engineer.scene.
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
    png, info = PIC.render(scene, basis, mesh=mesh, highlight=["F5", "F3"], label="parts")
    img = _pixels(png)
    red = (np.abs(img - PIC.EDGE_HIGHLIGHT.astype(int)).sum(axis=2) < 40)
    assert red.sum() > 200, red.sum()                                  # the 4 mm side face's outline
    assert info["highlights_shown"] == ["F5"] and "F5" in info["labels_shown"]
    # the end face at x = 0 faces away from the default view: said, so the camera can be turned
    assert info.get("highlights_hidden") == ["F3"] and "turn the camera" in info["highlights_note"]


def _set_scene():
    """The plate with what the picture set reads: face rows (centre, box, wall), by_id, and measured facts - one
    inverted element near x = 2, a worst-shaped one at x = 150, a 3x growth jump at x = 5, the 4 mm side faces
    measured at 3 mm (thin: about 1.3 across) and an end face F3 asked at 1 mm but measured at 0.5 mm."""
    scene, mesh = _fine_plate()
    rows = [
        {"id": "F1", "tag": 1, "centre_mm": [100, 50, 4], "box_mm": [0, 0, 4, 200, 100, 4], "thinnest_mm": 4.0},
        {"id": "F2", "tag": 2, "centre_mm": [100, 50, 0], "box_mm": [0, 0, 0, 200, 100, 0], "thinnest_mm": 4.0},
        {"id": "F3", "tag": 3, "centre_mm": [0, 50, 2], "box_mm": [0, 0, 0, 0, 100, 4], "thinnest_mm": 100.0},
        {"id": "F4", "tag": 4, "centre_mm": [200, 50, 2], "box_mm": [200, 0, 0, 200, 100, 4], "thinnest_mm": 100.0},
        {"id": "F5", "tag": 5, "centre_mm": [100, 0, 2], "box_mm": [0, 0, 0, 200, 0, 4], "thinnest_mm": 4.0},
        {"id": "F6", "tag": 6, "centre_mm": [100, 100, 2], "box_mm": [0, 100, 0, 200, 100, 4], "thinnest_mm": 4.0}]
    scene.facts["faces"] = [{**r, "parts": ["P1"]} for r in rows]
    scene.by_id = {r["id"]: r for r in scene.facts["faces"]}
    mesh.facts = {
        "bad_elements": {"floor": 0.1, "worst": [
            {"shape": -0.2, "at_mm": [2.0, 30.0, 4.0], "size_mm": 0.1, "touches": ["F1"]},
            {"shape": 0.05, "at_mm": [150.0, 60.0, 4.0], "size_mm": 0.5, "touches": ["F1"]}]},
        "growth": {"max": 3.1, "worst_at": [{"at_mm": [5.0, 50.0, 4.0], "ratio": 3.1, "sizes_mm": [0.16, 0.5]}]},
        "faces": {"F1": {"median": 0.5}, "F2": {"median": 0.5}, "F3": {"median": 0.5}, "F4": {"median": 0.5},
                  "F5": {"median": 3.0}, "F6": {"median": 3.0}}}
    lines = [{"id": "A1", "says": "1 mm on the end F3", "measure": {"what": "element_size", "where": ["F3"]},
              "target": 1.0, "tolerance_pct": 20}]
    return scene, mesh, lines


def test_the_build_lists_its_bad_spots_by_kind_for_the_model_to_choose_from():
    from meshpipeline.engineer import picture_set as PS
    scene, mesh, lines = _set_scene()
    rows = PS.spots(scene, mesh, lines, {"A1": 0.5}, fea=True)
    assert [r["id"] for r in rows] == [f"S{k}" for k in range(1, len(rows) + 1)]
    kinds = [r["kind"] for r in rows]
    assert kinds == ["inverted", "worst shape", "size missed the ask", "thin wall", "thin wall", "growth jump"]
    assert rows[0]["at_mm"] == [2.0, 30.0, 4.0] and "inverted" in rows[0]["why"]
    assert "measured 0.5 mm" in rows[2]["why"] and rows[2]["highlight"] == ["F3"]
    assert "about 1.3 across" in rows[3]["why"]
    assert "3.1 times" in rows[5]["why"]
    # nothing is listed for its fineness alone, and a CFD mesh's thin walls are not an FEA through-wall count
    assert "thin wall" not in [r["kind"] for r in PS.spots(scene, mesh, lines, {"A1": 0.5}, fea=False)]
    assert set(PS.brief(rows)[0]) <= {"id", "kind", "why", "at_mm", "label"}


def test_the_views_a_model_asks_for_are_drawn_as_one_numbered_sheet_in_its_order():
    from meshpipeline.engineer import picture_set as PS
    scene, mesh, lines = _set_scene()
    cands = PS.spots(scene, mesh, lines, {"A1": 0.5}, fea=True)
    items, unknown = PS.resolve(scene, mesh, ["S3", "F4", {"why": "the band edge", "at_mm": [5, 0, 4],
                                                           "radius_mm": 6}, "opposite", "F99"], cands, None)
    assert [it["kind"] for it in items] == ["size missed the ask", "place", "chosen", "whole"] and unknown == ["F99"]
    sheet, captions, singles = PS.draw(scene, mesh, items)
    img = _pixels(sheet)
    assert img.shape[:2] == (2 * (PS.TILE_H + 4) + 4, PS.COLUMNS * (PS.TILE_W + 4) + 4)
    assert [c["view"] for c in captions] == [1, 2, 3, 4] and len(singles) == 4
    assert captions[0]["spot"] == "S3" and "colour_scale" in captions[0]
    for j in range(4):                                                    # no tile left blank
        tile = img[4 + (j // 3) * (PS.TILE_H + 4):][:PS.TILE_H, 4 + (j % 3) * (PS.TILE_W + 4):][:, :PS.TILE_W]
        assert (np.abs(tile - PIC.BG.astype(int)).sum(axis=2) > 30).mean() > 0.05, j
    one = _pixels(singles[0])
    assert (np.abs(one - PIC.EDGE_HIGHLIGHT.astype(int)).sum(axis=2) < 40).sum() > 100  # F3 outlined


def test_a_whole_view_has_no_finest_place_insets_any_more():
    scene, mesh = _fine_plate()
    png, info = PIC.render(scene, view_basis(None, scene.box), mesh=mesh, label="parts")
    assert _pixels(png).shape[:2] == (720, 960) and "zoomed_views" not in info


def test_the_growth_measure_says_where_its_worst_jumps_are():
    from meshpipeline.engineer import gmsh_facts as GF
    # two tetrahedra sharing a face (2 mm beside 0.5 mm) far from two sharing a face (1 mm beside 1.1 mm)
    X = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [1, 1, 1],
                  [50, 0, 0], [51, 0, 0], [50, 1, 0], [50, 0, 1], [51, 1, 1]], float)
    conn = np.array([[0, 1, 2, 3], [1, 2, 3, 4], [5, 6, 7, 8], [6, 7, 8, 9]])
    C = X[conn].mean(axis=1)
    block = {"conn": conn, "h": np.array([0.5, 2.0, 1.0, 1.1]), "c": C}
    g = GF.growth([block])
    assert g["max"] == 4.0
    first = g["worst_at"][0]
    assert first["ratio"] == 4.0 and first["sizes_mm"] == [0.5, 2.0] and first["at_mm"][0] < 2
    assert len(g["worst_at"]) == 2 and g["worst_at"][1]["at_mm"][0] > 49
