# Responsibility: Verify the plate's cells seeded for rows (engines/plate_cells.py): a rounded pocket floor becomes an
# O-grid of five four-sided pieces, all of its column; a bolt in the plate's edge becomes a half-washer (the hole's
# half-disc taken out, a ring with spokes round it), a bolt through the plate a whole ring; a ring with no room is not
# made; and a body asked as a shell that is not a flat plate is meshed on its own mid-surface (model_build).
# Boundaries: OpenCASCADE parts built here; the last test meshes (the mid-surface extraction and the shell mesher).
from __future__ import annotations

import math

import numpy as np
import pytest

pytest.importorskip("OCP.BRepPrimAPI")

from tests.fea_fixtures import _box, _cut, _cyl, _edges_where, _fillet  # noqa: E402

from meshpipeline.engines import plate_cells as pc  # noqa: E402
from meshpipeline.engines import plate_prism as pp  # noqa: E402


def _pocketed(hole: bool = False):
    """A 120 x 80 x 8 plate (z up) with a 60 x 40 pocket 5 deep, its four corners filleted at 5 mm."""
    pocket = _box(30, 20, 3, 60, 40, 10)
    vertical = _edges_where(pocket, lambda b: abs(b[0] - b[3]) < 1e-6 and abs(b[1] - b[4]) < 1e-6)
    pocket = _fillet(pocket, vertical, 5.0)
    s = _cut(_box(0, 0, 0, 120, 80, 8), pocket)
    if hole:
        s = _cut(s, _cyl(15, 40, -1, 3.3, 12))
    return pp.solids_of(s)[0]


def test_a_rounded_pocket_floor_becomes_an_o_grid():
    pr = pp.read(_pocketed())
    area, n = float(pr.cell_areas.sum()), len(pr.cells)
    floor = [k for k in range(n) if abs(pr.column(k)[0] - 3.0) < 1e-6]
    assert len(floor) == 1
    got = pc.seed(pr, size_mm=5.0)
    assert got["pockets"] == 1 and len(pr.cells) == n + 4                 # the floor: an inner rectangle + 4 bands
    assert abs(float(pr.cell_areas.sum()) - area) < 1e-3 * area
    thin = [k for k in range(len(pr.cells)) if abs(pr.column(k)[0] - 3.0) < 1e-6]
    assert len(thin) == 5
    # four sides each: the inner rectangle's four lines; a band's inner side, two cuts and its outer side (half an
    # arc, the wall, half an arc - three edges)
    assert sorted(len(pc._edges(pr.cells[k])) for k in thin) == [4, 6, 6, 6, 6]


def test_a_bolt_in_the_edge_is_a_half_washer_and_one_through_is_a_ring(tmp_path):
    pytest.importorskip("gmsh")
    from meshpipeline.engines import plate_sweep as ps

    pr = pp.read(_pocketed(hole=True))
    area = float(pr.cell_areas.sum())
    bolts = [(1, np.array([0.0, 10.0, 4.0]), 2.5, "edge"),        # tapped into the plate's end, axis along x
             (2, np.array([15.0, 40.0, 4.0]), 3.3, "through")]
    got = pc.seed(pr, size_mm=5.0, bolts=bolts)
    ws = {w.bolt: w for w in got["washers"]}
    assert set(ws) == {1, 2} and ws[1].edge and not ws[2].edge
    assert ws[1].r_out == pytest.approx(1.5 * 5.0) and ws[1].r_in == 2.5
    # the washers' discs are out of the cells (the quad mesher meshes round them) ...
    gone = math.pi * ws[1].r_out ** 2 / 2 + math.pi * (ws[2].r_out ** 2 - 3.3 ** 2)
    assert float(pr.cell_areas.sum()) == pytest.approx(area - gone, rel=1e-4)
    # ... and filled with rings of quads on the mesher's nodes round them: no triangle inside, the rim the inner ring
    flat = ps.mesh_flat(pr, tmp_path, size_mm=5.0, washers=got["washers"])
    for w in ws.values():
        assert w.made and w.made["quads"] >= 3 and len(w.made["rim"]) >= 3
        rim = flat.xyz[w.made["rim"]] - w.centre
        assert np.allclose(np.linalg.norm(rim[:, :2], axis=1), w.r_in, atol=1e-6)
        for tri in flat.trias:
            mid = flat.xyz[tri].mean(axis=0) - w.centre
            assert np.linalg.norm(mid[:2]) > w.r_out - 1e-6
    # every element of the plate in a cell (its column): the rings too
    assert (flat.cell >= 0).all()
    # the filled area is the discs' (less the edge bolt's hole half-disc, which stays open)
    xy = flat.xyz[:, :2]

    def quad_area(q):
        p = xy[q]
        return 0.5 * abs((p[2, 0] - p[0, 0]) * (p[3, 1] - p[1, 1]) - (p[3, 0] - p[1, 0]) * (p[2, 1] - p[0, 1]))

    nq0 = len(flat.quads) - sum(w.made["quads"] for w in ws.values())
    ring_area = sum(quad_area(q) for q in flat.quads[nq0:])
    want = math.pi * (ws[1].r_out ** 2 - 2.5 ** 2) / 2 + math.pi * (ws[2].r_out ** 2 - 3.3 ** 2)
    assert ring_area == pytest.approx(want, rel=0.12)                  # polygons inside the circles


def test_no_ring_where_there_is_no_room():
    pr = pp.read(_pocketed())
    # a hole 1 mm from the plate's end: no ring fits
    got = pc.seed(pr, size_mm=5.0, bolts=[(1, np.array([4.3, 10.0, 4.0]), 3.3, "through")])
    assert got["washers"] == []


def test_a_shell_that_is_not_a_flat_plate_is_meshed_on_its_mid_surface(tmp_path):
    pytest.importorskip("gmsh")
    from tests.fea_fixtures import bracket

    from meshpipeline.contracts import model_spec as MS
    from meshpipeline.engines import model_build as MB

    spec = MS.empty()
    spec["bodies"] = {"Part_1": {"treatment": "shell"}}
    m, rec = MB.build(None, tmp_path, names=["Part_1"], spec_raw=spec, solids=[bracket()])
    b = rec["bodies"]["Part_1"]
    assert b["mesh"] == "mid-surface shell", b
    assert "not a flat plate" in b["mid_surface"] or "prism" in b["mid_surface"]
    assert b["quads"] > 0 and "CQUAD4" in m.count()
