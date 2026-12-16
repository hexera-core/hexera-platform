# Responsibility: Verify the CFD simplification check's case (engines/snappy/cfd_check_case): the standard box laid along the flow, the flow along a part's longest extent when its run named none, and a case rendered by the product's own dictionaries - its feature level relaxed for a mesh-level candidate, the standard test flow written when it is solved.
# Boundaries: renders dictionaries from a small STL; nothing is meshed or solved.
from __future__ import annotations

import pytest
from tests._geometry_support import prepared_surface

from meshpipeline.engines.snappy import cfd_check_case as C
from meshpipeline.sandbox.foam_case_guard import scan_case_dicts


def test_the_standard_box_is_two_lengths_upstream_and_across_and_five_downstream_along_the_flow():
    lo, hi = C.standard_box((0, 0, 0), (1, 1, 1), 1.0, (1.0, 0.0, 0.0))
    assert lo == [-2.0, -2.0, -2.0] and hi == [6.0, 3.0, 3.0]
    lo, hi = C.standard_box((0, 0, 0), (1, 1, 1), 1.0, (0.0, -1.0, 0.0))     # the flow leaves by -y
    assert lo == [-2.0, -5.0, -2.0] and hi == [3.0, 3.0, 3.0]


def test_a_run_that_named_no_flow_is_checked_along_the_parts_longest_extent():
    assert C.longest_axis((0, 0, 0), (1, 5, 2)) == (0.0, 1.0, 0.0)


def _box_stl(path):
    """A 40 x 20 x 10 mm block with a 2 mm step on one face, as a metres STL."""
    import numpy as np
    def quad(a, b, c, d):
        return [(a, b, c), (a, c, d)]
    v = np.array([[0, 0, 0], [0.04, 0, 0], [0.04, 0.02, 0], [0, 0.02, 0],
                  [0, 0, 0.01], [0.04, 0, 0.01], [0.04, 0.02, 0.01], [0, 0.02, 0.01]])
    tris = (quad(0, 3, 2, 1) + quad(4, 5, 6, 7) + quad(0, 1, 5, 4) + quad(1, 2, 6, 5) + quad(2, 3, 7, 6)
            + quad(3, 0, 4, 7))
    with open(path, "w") as fh:
        fh.write("solid block\n")
        for t in tris:
            p = v[list(t)]
            n = np.cross(p[1] - p[0], p[2] - p[0])
            n = n / (np.linalg.norm(n) or 1.0)
            fh.write(f" facet normal {n[0]} {n[1]} {n[2]}\n  outer loop\n")
            for q in p:
                fh.write(f"   vertex {q[0]} {q[1]} {q[2]}\n")
            fh.write("  endloop\n endfacet\n")
        fh.write("endsolid block\n")
    return path


def test_a_case_is_rendered_with_the_products_dictionaries_relaxed_for_a_mesh_level_candidate(tmp_path):
    surface = prepared_surface(_box_stl(tmp_path / "block.stl"))
    box = C.standard_box((0, 0, 0), (0.04, 0.02, 0.01), 0.04, (1.0, 0.0, 0.0))
    full = C.render_check_case(surface, tmp_path / "original", budget=500_000, flow=(1, 0, 0), box=box)
    relaxed = C.render_check_case(surface, tmp_path / "relax1", budget=500_000, flow=(1, 0, 0), box=box,
                                  feature_offset=1)
    assert relaxed["feature_offset"] == 1 and relaxed["feature_level"] <= full["feature_level"]
    assert full["box"] == relaxed["box"] == [list(box[0]), list(box[1])]      # one box for every case of a check
    for case in ("original", "relax1"):
        d = tmp_path / case
        assert (d / "system" / "snappyHexMeshDict").exists() and (d / "0.orig" / "U").exists()
        assert scan_case_dicts(d) is None                                      # the guard passes what it wrote
    mesh_only = C.render_check_case(surface, tmp_path / "gate", budget=500_000, flow=(1, 0, 0), solve=False)
    assert not (tmp_path / "gate" / "0.orig").exists() and mesh_only["planned_cells"]


@pytest.mark.parametrize("offset", [0, 3])
def test_a_relaxation_never_goes_under_the_surface_level(tmp_path, offset):
    surface = prepared_surface(_box_stl(tmp_path / "block.stl"))
    r = C.render_check_case(surface, tmp_path / f"c{offset}", budget=500_000, flow=(1, 0, 0), feature_offset=offset)
    assert r["feature_level"] >= max(r["surface_level"])


def test_a_further_placement_is_the_same_case_with_its_background_grid_moved_a_fraction_of_a_cell(tmp_path):
    import re

    from meshpipeline.cad.analysis import analyze_surface
    surface = prepared_surface(_box_stl(tmp_path / "block.stl"))
    box = C.standard_box((0, 0, 0), (0.04, 0.02, 0.01), 0.04, (1.0, 0.0, 0.0))
    placed = C.placed_box(box, analyze_surface(surface), 500_000, 1 / 3)
    C.render_check_case(surface, tmp_path / "own", budget=500_000, flow=(1, 0, 0), box=box)
    C.render_check_case(surface, tmp_path / "again", budget=500_000, flow=(1, 0, 0), box=placed)
    own, again = ((tmp_path / d / "system" / "blockMeshDict").read_text() for d in ("own", "again"))
    cells = re.search(r"hex \([^)]*\)\s*\(([^)]*)\)", own)
    assert cells and cells.group(0) in again and own != again              # as many cells, elsewhere
    for i, div in enumerate(int(v) for v in cells.group(1).split()):
        cell = (box[1][i] - box[0][i]) / div
        assert placed[0][i] - box[0][i] == pytest.approx(cell / 3) == placed[1][i] - box[1][i]


def test_the_check_is_as_fine_on_the_part_as_the_run_at_the_fewest_cells_that_are(monkeypatch):
    # the heat sink: surface level 2 under 4M cells and 3 from there on; its check at 1M read 4.2% where its run's
    # own mesh moves 1.7% (CFD-NOTES, 16 Dec)
    import meshpipeline.cad.analysis as A

    def plan(analysis, *, max_cells, **k):
        s = 2 if max_cells < 4_000_000 else 3
        return {"base_cell": 0.005, "surface_level": (s, s), "feature_level": s + 2}
    monkeypatch.setattr(A, "recommend_refinement", plan)
    assert C.run_level_cells({}, 8_000_000, 1_000_000) == 4_000_000
    assert C.run_level_cells({}, 350_000_000, 1_000_000) == 4_000_000
    assert C.run_level_cells({}, 2_000_000, 1_000_000) == 1_000_000          # the run's own plan is no finer
    assert C.run_level_cells({}, 500_000, 1_000_000) == 500_000              # ...nor is the check ever finer than it
