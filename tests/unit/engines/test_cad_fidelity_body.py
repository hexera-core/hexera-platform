# Responsibility: Verify the CAD check cannot be passed by coarseness (VER-20): a mesh farther from a thin part than the part is thick, or whose wall stands off the CAD by more than half a percent of the body's size, is a concern said in one plain sentence, though every cell-relative measure passes; a mesh on the CAD still passes.
# Boundaries: engines/cad_fidelity.py on synthetic external workspaces (a metre CAD, a boundary written as foamToVTK writes one); no mesher runs.
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

pv = pytest.importorskip("pyvista")

from meshpipeline.engines import cad_fidelity as F  # noqa: E402

ROLES = [{"name": "body", "type": "wall"}, {"name": "farfield", "type": "farfield"}]


def _ws(tmp_path: Path, cad_bounds, mesh_bounds, *, level=2) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True)
    pv.Box(bounds=cad_bounds, level=8).triangulate().save(str(ws / "input.stl"))
    body = pv.Box(bounds=mesh_bounds, level=level, quads=True).compute_normals(
        cell_normals=True, point_normals=False, auto_orient_normals=True).flip_faces()
    far = pv.Box(bounds=(-5, 6, -5, 5.5, -5, 5.5), level=2, quads=True).extract_surface(algorithm="dataset_surface")
    d = ws / "VTK" / "case_0" / "boundary"
    d.mkdir(parents=True)
    body.extract_surface(algorithm="dataset_surface").save(str(d / "body.vtp"))
    far.save(str(d / "farfield.vtp"))
    (ws / "mesh_manifest.json").write_text(json.dumps(
        {"flow_topology": "external", "patch_types": {"body": "wall", "farfield": "patch"}, "quality": {}}))
    return ws


def test_a_coarse_mesh_that_misses_a_thin_part_is_a_concern_in_plain_words(tmp_path):
    # a 10 mm plate meshed as a 60 mm slab of 0.25 m cells: 25 mm off - a tenth of a cell, so every cell measure
    # passes, but the mesh is farther from the CAD than the part is thick
    ws = _ws(tmp_path, (0, 1, 0, 0.5, 0, 0.01), (0, 1, 0, 0.5, -0.025, 0.035))
    rec = F.measure(ws, intake_patches=ROLES, flow="external")
    assert rec["verdicts"]["mesh_to_cad"] == F.PASS and rec["verdicts"]["cad_to_mesh"] == F.PASS
    body = rec["surface"]["body"]
    assert body["rule"] == F.BODY_RULE
    assert body["cad_to_mesh"]["thin_missed_share"] > 0.5
    assert body["thin_worst_m"] == pytest.approx(0.025, rel=0.05)
    assert body["thin_worst_thickness_m"] == pytest.approx(0.01, rel=0.05)
    # VER-21: where it is, and the wall cell against the thinnest 5% of the CAD - for the reviewer
    assert len(body["thin_worst_at"]) == 3 and -0.03 < body["thin_worst_at"][2] < 0.04
    assert body["wall_cell_m"] > 0.05 and body["cad_thin5_m"] == pytest.approx(0.01, rel=0.05)
    assert rec["verdicts"]["follows_body"] == F.CONCERN
    said = " ".join(F.concerns(rec))
    assert "The mesh does not follow thin parts of your CAD: up to 25 mm away where the part is about 10 mm thick." \
        in said
    # VER-22: 0.25 m cells on a 10 mm plate - said in plain words as cells across
    assert body["thin5_cells_across"] < F.THIN_CELLS_ACROSS_MIN
    assert "Thin parts of your CAD, about 10 mm thick, get less than a tenth of a cell across" in said


def test_a_wall_standing_off_a_chunky_body_by_more_than_half_a_percent_of_it_is_a_concern(tmp_path):
    # a 1 m block meshed 12 mm proud on every side with 0.25 m cells: under a cell, but 1% of the body's diagonal
    ws = _ws(tmp_path, (0, 1, 0, 0.5, 0, 0.5), (-0.012, 1.012, -0.012, 0.512, -0.012, 0.512))
    rec = F.measure(ws, intake_patches=ROLES, flow="external")
    assert rec["verdicts"]["mesh_to_cad"] == F.PASS and rec["verdicts"]["cad_to_mesh"] == F.PASS
    body = rec["surface"]["body"]
    assert body["mesh_to_cad"]["size_missed_share"] > 0.9
    assert body["cad_to_mesh"]["thin_missed_share"] == 0
    assert rec["verdicts"]["follows_body"] == F.CONCERN
    said = " ".join(F.concerns(rec))
    assert "does not follow your CAD closely" in said and "half a percent of your part's size" in said


def test_a_mesh_on_a_thin_part_passes(tmp_path):
    # a 50 mm plate meshed on its CAD with cells of about 11 mm: on the part, and over 2 cells across it
    ws = _ws(tmp_path, (0, 1, 0, 0.5, 0, 0.05), (0, 1, 0, 0.5, 0, 0.05), level=60)
    rec = F.measure(ws, intake_patches=ROLES, flow="external")
    assert rec["verdicts"]["follows_body"] == F.PASS, rec["surface"]["body"]
    assert rec["surface"]["body"]["cad_to_mesh"]["body_missed_share"] == 0
    assert rec["surface"]["body"]["thin5_cells_across"] >= F.THIN_CELLS_ACROSS_MIN
    assert np.isfinite(rec["surface"]["body"]["size_limit_m"])
    assert rec["verdict"] == F.PASS, rec


def _solids_ws(tmp_path: Path, cad_boxes, mesh_boxes, *, level=2) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True)
    pv.merge([pv.Box(bounds=b, level=8).triangulate() for b in cad_boxes]).extract_surface(
        algorithm="dataset_surface").save(str(ws / "input.stl"))
    body = pv.merge([pv.Box(bounds=b, level=level, quads=True) for b in mesh_boxes]).extract_surface(
        algorithm="dataset_surface").compute_normals(cell_normals=True, point_normals=False,
                                                     auto_orient_normals=True).flip_faces()
    far = pv.Box(bounds=(-5, 6, -5, 5.5, -5, 5.5), level=2, quads=True).extract_surface(algorithm="dataset_surface")
    d = ws / "VTK" / "case_0" / "boundary"
    d.mkdir(parents=True)
    body.extract_surface(algorithm="dataset_surface").save(str(d / "body.vtp"))
    far.save(str(d / "farfield.vtp"))
    (ws / "mesh_manifest.json").write_text(json.dumps(
        {"flow_topology": "external", "patch_types": {"body": "wall", "farfield": "patch"}, "quality": {}}))
    return ws


def test_a_ragged_thin_strip_is_judged_on_its_own_area(tmp_path):
    # VER-22: a block with a 4 mm fin; the mesh carries the fin as a 30 mm slab. The fin is 0.2% of the wall, so
    # VER-20's share of the whole surface never reaches 1% - over the thin part's own area nearly all of it misses
    block, fin = (0, 1, 0, 0.5, 0, 0.5), (1.0, 1.02, 0.2, 0.3, 0.248, 0.252)
    ws = _solids_ws(tmp_path, [block, fin], [block, (1.0, 1.02, 0.2, 0.3, 0.235, 0.265)])
    rec = F.measure(ws, intake_patches=ROLES, flow="external")
    c2m = rec["surface"]["body"]["cad_to_mesh"]
    assert c2m["thin_missed_share"] < F.CAD_MISSED_CONCERN
    assert c2m["thin_part_missed_share"] > F.THIN_PART_MISSED_CONCERN
    assert rec["verdicts"]["follows_body"] == F.CONCERN
    assert "The mesh does not follow thin parts of your CAD" in " ".join(F.concerns(rec))


def _plate_with_knife_edge():
    """A 10 mm plate, 1 m by 0.5 m, whose last 20 mm closes to a knife edge."""
    def grid(x0, x1, z, nx, flip=False):
        xs, ys = np.linspace(x0, x1, nx + 1), np.linspace(0.0, 0.5, 11)
        out = []
        for i in range(nx):
            for j in range(10):
                a, b = [xs[i], ys[j], z(xs[i])], [xs[i + 1], ys[j], z(xs[i + 1])]
                c, d = [xs[i + 1], ys[j + 1], z(xs[i + 1])], [xs[i], ys[j + 1], z(xs[i])]
                tri = [[a, b, c], [a, c, d]]
                out += [t[::-1] for t in tri] if flip else tri
        return out
    top = grid(0.0, 1.0, lambda _x: 0.01, 50) + grid(1.0, 1.02, lambda x: 0.01 * (1.0 - (x - 1.0) / 0.02), 10)
    bottom = grid(0.0, 1.02, lambda _x: 0.0, 60, flip=True)
    T = np.asarray(top + bottom, dtype=float)
    pts = T.reshape(-1, 3)
    return F.Surface(pts, np.arange(len(pts)).reshape(-1, 3), np.full(len(T), 0.004))


def test_a_knife_edge_does_not_make_a_good_mesh_under_resolved():
    # the thinnest 5% of the CAD's area holds the knife edge (thickness to nothing) and the plate beside it: its
    # area-weighted median is the plate's 10 mm, so 4 mm cells read 2.5 across - not the edge's zero
    cad = _plate_with_knife_edge()
    n = cad.n
    tri = np.arange(n)
    w = cad.areas()
    zero = np.zeros(n)
    rec = F._against_body(cad, 1.2, m2c=(None, None, None, None), c2m=(zero, w, tri, cad.centroids()),
                          wall_cell=0.004, c2m_cell=np.full(n, 0.004))
    assert rec["thin5_m"] == pytest.approx(0.01, rel=0.1)
    assert rec["thin5_cells_across"] >= F.THIN_CELLS_ACROSS_MIN
    # the same CAD at 20 mm cells: half a cell across - said
    coarse = F._against_body(cad, 1.2, m2c=(None, None, None, None), c2m=(zero, w, tri, cad.centroids()),
                             wall_cell=0.02, c2m_cell=np.full(n, 0.02))
    assert coarse["thin5_cells_across"] < F.THIN_CELLS_ACROSS_MIN
    assert "get about 0.5 cells across; the mesh cannot follow them closely" in F.body_words(coarse)


def test_the_body_judgement_stays_small_on_a_million_face_cad():
    # VER-20/22 read the thickness at the sampled points only: on a 1 M-triangle CAD with the check's full samples
    # (120 k each side) the judgement's own numpy memory stays well under a gigabyte. The global edge match alone
    # (_tessellation_sag on every face) would cost about 0.5 kB a triangle; a regression back to it trips this
    import tracemalloc
    n_side = 290
    xs = np.linspace(0.0, 1.0, n_side + 1)
    X, Y = np.meshgrid(xs, xs, indexing="ij")

    def face(z, axis, flip):
        corners = [np.stack([X[i0:i1, j0:j1], Y[i0:i1, j0:j1]], -1).reshape(-1, 2)
                   for i0, i1, j0, j1 in ((0, -1, 0, -1), (1, None, 0, -1), (1, None, 1, None), (0, -1, 1, None))]
        a, b, c, d = (np.insert(q, axis, z, axis=1) for q in corners)
        t = np.concatenate([np.stack([a, b, c], 1), np.stack([a, c, d], 1)])
        return t[:, ::-1] if flip else t
    T = np.concatenate([face(0.0, 2, True), face(0.002, 2, False), face(0.0, 0, True), face(1.0, 0, False),
                        face(0.0, 1, True), face(1.0, 1, False)])
    pts = T.reshape(-1, 3)
    cad = F.Surface(pts, np.arange(len(pts)).reshape(-1, 3), np.zeros(len(T)))
    assert cad.n > 1_000_000
    rng = np.random.default_rng(0)
    rows = rng.choice(cad.n, 120_000, replace=False)
    zero, w = np.zeros(len(rows)), np.ones(len(rows))
    tracemalloc.start()
    rec = F._against_body(cad, 1.7, m2c=(zero, w, rows, cad.centroids()[rows]),
                          c2m=(zero, w, rng.choice(cad.n, 120_000, replace=False), cad.centroids()[rows]),
                          wall_cell=0.002, c2m_cell=np.full(len(rows), 0.002))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert rec["thin5_m"] == pytest.approx(0.002, rel=0.1)
    assert peak < 700e6, f"{peak / 1e6:.0f} MB"


def test_under_a_tenth_of_a_cell_across_is_said_in_plain_words():
    # the site aircraft: 0.041 cells across its thinnest 5% read as "about 0.0 cells across" - now plain words
    from meshpipeline.engines.thin_body import across_words
    assert across_words(0.041) == "less than a tenth of a cell across"
    assert across_words(0.0) == "less than a tenth of a cell across"
    assert across_words(0.1) == "about 0.1 cells across" and across_words(0.7) == "about 0.7 cells across"
    said = F.body_words({"thin5_cells_across": 0.041, "thin5_m": 0.0015})
    assert said == ("Thin parts of your CAD, about 1.5 mm thick, get less than a tenth of a cell across; the mesh "
                    "cannot follow them closely.")
    assert "0.0 cells" not in said


def test_the_worst_thin_spot_at_a_sharp_edge_is_said_as_one():
    # VER-23: the plate's last 20 mm closes over 10 mm - an edge of about 27 degrees; its flat middle has none
    cad = _plate_with_knife_edge()
    assert F.edge_angle_near(cad, [1.02, 0.25, 0.0], 0.04) == pytest.approx(26.6, abs=1.0)
    assert F.edge_angle_near(cad, [0.5, 0.25, 0.01], 0.04) is None
    body = {"thin_worst_m": 0.0043, "thin_worst_thickness_m": 0.0011, "thin_worst_edge_deg": 11.0,
            "cad_to_mesh": {"thin_part_missed_share": 0.2}}
    said = F.body_words(body)
    assert said.startswith("The mesh does not follow thin parts of your CAD: up to 4.3 mm away where the part is "
                           "about 1.1 mm thick. The worst spot is a sharp edge (it closes at about 11°)")
    assert "stops short of the very tip" in said
    # a square plate edge is no knife edge: not said
    assert "sharp edge" not in F.body_words({**body, "thin_worst_edge_deg": 90.0})
    # the check records it where the worst spot is
    n = cad.n
    far = np.where(cad.centroids()[:, 0] > 1.015, 0.03, 0.0)       # 30 mm off at the edge's last strip
    rec = F._against_body(cad, 1.2, m2c=(None, None, None, None),
                          c2m=(far, cad.areas(), np.arange(n), cad.centroids()), wall_cell=0.004,
                          c2m_cell=np.full(n, 0.004))
    assert rec["thin_worst_edge_deg"] == pytest.approx(26.6, abs=1.5)
