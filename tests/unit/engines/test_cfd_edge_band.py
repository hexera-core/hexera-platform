"""AIVOL-10: the CFD edge band - the wall edge read from the mesh, followed (a ring, a corner), and the cells along
it made smaller in bands by distance from the edge, never a ball round a point."""
from __future__ import annotations

import numpy as np
from tests.unit.engines.test_cfd_local_refine import hex_grid

from meshpipeline.engines import cfd_edge_band as EB
from meshpipeline.engines import cfd_local_refine as LR
from meshpipeline.engines.volume_ai_mesh import from_polymesh


def _case(tmp_path, v):
    """The grid written as an OpenFOAM case (the splitter's own writer, nothing split)."""
    src = tmp_path / "src"
    (src / "constant" / "polyMesh").mkdir(parents=True)
    blocks = "".join(f"    {p['name']}\n    {{\n        type            wall;\n        inGroups        List<word> 1(wall);"
                     f"\n        nFaces          {p['n']};\n        startFace       {p['start']};\n    }}\n"
                     for p in v.patches)
    (src / "constant" / "polyMesh" / "boundary").write_text(
        "FoamFile\n{\n    version 2.0;\n    format ascii;\n    class polyBoundaryMesh;\n    object boundary;\n}\n\n"
        f"{len(v.patches)}\n(\n{blocks})\n")
    LR.write_split(src, tmp_path / "case", LR.split_cells(v, np.zeros(0, np.int64)), unit_mm=1000.0)
    return tmp_path / "case"


def test_the_wall_edges_of_a_box_are_its_12_edges_and_nothing_on_its_flat_faces():
    v = hex_grid(np.arange(9.0), np.arange(9.0), np.arange(9.0))
    pairs, faces = EB.wall_edges(v)
    assert len(pairs) == 12 * 8 and faces.shape == (96, 2)
    P = v.points
    on_edge = ((P[pairs] == 0.0) | (P[pairs] == 8.0)).sum(axis=2) >= 2          # two coordinates on the box's skin
    assert on_edge.all()


def test_the_edge_in_a_box_is_its_part_there_and_whole_follows_it_to_the_corners():
    v = hex_grid(np.arange(9.0), np.arange(9.0), np.arange(9.0))
    box = [[2.0, -0.5, -0.5], [6.0, 0.5, 0.5]]                                   # round the middle of the x edge
    e = EB.edge_in(v, box)
    assert e["pieces"] == 4 and abs(e["length_mm"] - 4.0) < 1e-9 and abs(e["h_mm"] - 1.0) < 1e-9
    seg = np.asarray(e["segments"])
    assert np.all(seg[..., 1:] == 0.0) and seg[..., 0].min() == 2.0 and seg[..., 0].max() == 6.0
    w = EB.edge_in(v, box, whole=True)
    seg = np.asarray(w["segments"])
    assert w["pieces"] == 8 and np.all(seg[..., 1:] == 0.0)                      # the whole edge, not round a corner
    assert EB.edge_in(v, [[3.0, 3.0, -0.5], [5.0, 5.0, 0.5]]) is None            # the middle of a flat face


def test_an_edge_is_followed_round_a_ring_and_stopped_by_a_corner():
    a = np.linspace(0.0, 2 * np.pi, 33)[:-1]
    P = np.c_[np.cos(a), np.sin(a), 0 * a]
    ring = np.c_[np.arange(32), (np.arange(32) + 1) % 32]
    assert EB.follow(P, ring, np.array([5])).all()                               # a circle comes back to itself
    P = np.array([[0.0, 0, 0], [1, 0, 0], [2, 0, 0], [2, 1, 0], [2, 2, 0]])
    ell = np.array([[0, 1], [1, 2], [2, 3], [3, 4]])
    assert EB.follow(P, ell, np.array([0])).tolist() == [True, True, False, False]


def test_near_an_edge_is_a_strip_along_it_not_a_ball():
    seg = [[[0.0, 0, 0], [10.0, 0, 0]]]
    pts = np.array([[5.0, 0.9, 0], [5.0, 1.1, 0], [0.5, 0.0, 0.95], [9.5, -0.95, 0], [10.9, 0, 0], [11.2, 0, 0]])
    assert LR.near_segments(pts, seg, 1.0).tolist() == [True, False, True, True, True, False]
    assert not LR.near_segments(pts, [], 1.0).any()


def test_the_bands_halve_most_at_the_edge_and_once_less_each_band_out():
    v = hex_grid(np.arange(9.0), np.arange(9.0), np.arange(9.0))
    region = {"box": [[2.0, -0.5, -0.5], [6.0, 0.5, 0.5]]}
    p = EB.plan_edge_band(v, region, levels=2)
    assert [(b["reach_mm"], b["halved"]) for b in p["bands"]] == [(3.0, 2), (6.0, 1)]
    assert len(EB.plan_edge_band(v, region, levels=5)["bands"]) == EB.MAX_LEVELS
    assert EB.plan_edge_band(v, region, levels=1, reach_mm=2.5)["bands"] == [{"reach_mm": 2.5, "halved": 1}]
    assert EB.plan_edge_band(v, {"box": [[3.0, 3.0, -0.5], [5.0, 5.0, 0.5]]}) is None


def test_the_tool_makes_two_bands_along_the_edge_and_leaves_the_rest_alone(tmp_path):
    v = hex_grid(np.arange(13.0), np.arange(13.0), np.arange(13.0))
    case = _case(tmp_path, v)
    region = {"box": [[3.0, -0.5, -0.5], [9.0, 0.5, 0.5]]}
    res = EB.edge_band(case, region, tmp_path / "out", lambda cmd, c: (0, "Mesh OK"), levels=2, reach_mm=4.0)
    assert res.ok, res.note
    assert res.cells_before == 12 ** 3 and res.cells_after > res.cells_before and res.outside_changed == 0
    assert "within 2 mm halved 2 times" in res.note and "within 4 mm halved 1 time" in res.note
    w = from_polymesh(res.mesh, unit_mm=1000.0)
    vol, cc = w.cell_geometry
    # distance from the banded part of the edge: the x axis from 3 to 9
    along = np.clip(cc[:, 0], 3.0, 9.0)
    d = np.linalg.norm(cc - np.c_[along, 0 * along, 0 * along], axis=1)
    tiny, half = vol < 0.02, (vol > 0.1) & (vol < 0.2)                           # 1/64 and 1/8 of a cell
    assert tiny.sum() >= 64 and half.sum() >= 64
    assert d[tiny].max() <= 2.0 + 0.5 and d[half].max() <= 4.0 + 1.5             # bands, each within its reach
    assert d[tiny].max() < d[half].max()
    assert np.ptp(cc[tiny, 0]) > 2 * max(np.ptp(cc[tiny, 1]), np.ptp(cc[tiny, 2]))  # a strip along x, not a ball
    assert np.isclose(vol[d > 7.0], 1.0).all()                                   # beyond the bands nothing changed


def test_no_edge_in_the_section_changes_nothing_and_says_so(tmp_path):
    v = hex_grid(np.arange(7.0), np.arange(7.0), np.arange(7.0))
    case = _case(tmp_path, v)
    res = EB.edge_band(case, {"box": [[2.0, 2.0, -0.5], [4.0, 4.0, 0.5]]}, tmp_path / "out",
                       lambda cmd, c: (0, "Mesh OK"))
    assert not res.ok and "no wall edge" in res.note and not (tmp_path / "out").exists()
    bad = EB.edge_band(tmp_path / "missing", {"box": [[0, 0, 0], [1, 1, 1]]}, tmp_path / "o2", lambda c, d: (0, ""))
    assert not bad.ok and bad.note


def test_the_menu_offers_the_band_for_cfd():
    from meshpipeline.engines import volume_ai_decide as VD
    menu = VD.menu_for("cfd")
    assert "edge_band" in menu and VD.status_of(menu, "edge_band") == "truly local today"
    assert set(menu["edge_band"]["args"]) == {"levels", "reach_mm", "whole_edge"}
