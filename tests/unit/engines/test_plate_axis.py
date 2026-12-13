# Responsibility: Pin PLAN-hex1 and PLAN-hex2 (11 Dec): the prism reading never fills a hole that goes right through the body - it sweeps along the holes when that keeps everything, keeps filling a blind tapped hole in a plate's edge, and leaves a body no axis sweeps as not a prism stack; a sweep that is empty or not the body's volume is never delivered (the bricks-and-tetrahedra mesh is); that mesh and the plain section put a ring of quads round a round hole along the sweep when there is room (PLAN-hex3); a mesh after a failed one is a real mesh (PLAN-hex4); a section its mesher leaves empty is meshed plain (PLAN-hex5); and a rectangle with round holes is laid out in rows with one ring a hole, no mesher (PLAN-hex6).
# Boundaries: OpenCASCADE parts built here; the last tests mesh small blocks (gmsh).
from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("OCP.BRepPrimAPI")

from tests.fea_fixtures import _box, _cut, _cyl  # noqa: E402

from meshpipeline.engines import plate_prism as pp  # noqa: E402


def _plate():
    return _box(0, 0, 0, 150, 100, 20)


def test_bores_right_through_along_the_plate_are_kept_and_the_sweep_runs_along_them():
    s = _plate()
    for y in (30.0, 70.0):
        s = _cut(s, _cyl(-1, y, 10, 7.15, 152, axis=(1, 0, 0)))
    solid = pp.solids_of(s)[0]
    pr = pp.read(solid)
    assert np.allclose(np.abs(pr.axis), [1, 0, 0]) and pr.sweepable
    assert pr.filled_mm3 == 0.0 and not pr.cross_holes and len(pr.holes) == 2 and all(h.through for h in pr.holes)
    assert pr.volume_mm3 == pytest.approx(150 * 100 * 20 - 2 * np.pi * 7.15 ** 2 * 150, rel=1e-6)
    assert "Swept along X" in pr.notes[0] and "every through hole kept" in pr.notes[0]
    # asked along the largest face's normal: the bores are not filled - the body is not a prism stack there
    z = pp.read(solid, axis=(0, 0, 1))
    assert z.filled_mm3 == 0.0 and len(z.kept_through) == 2 and not z.sweepable


def test_a_blind_tapped_hole_in_the_plates_edge_is_still_filled():
    s = _cut(_plate(), _cyl(-1, 50, 10, 3.0, 19, axis=(1, 0, 0)))            # 18 mm deep into the 150 mm plate
    pr = pp.read(pp.solids_of(s)[0])
    assert np.allclose(np.abs(pr.axis), [0, 0, 1]) and pr.sweepable
    assert len(pr.cross_holes) == 1 and not pr.kept_through
    assert pr.filled_mm3 == pytest.approx(np.pi * 9.0 * 18.0, rel=0.02)


def test_a_plain_plate_with_holes_through_its_thickness_reads_as_before():
    s = _cut(_plate(), _cyl(40, 50, -1, 5.0, 22))
    pr = pp.read(pp.solids_of(s)[0])
    assert np.allclose(np.abs(pr.axis), [0, 0, 1]) and pr.sweepable and pr.filled_mm3 == 0.0
    assert len(pr.holes) == 1 and not pr.notes[0].startswith("Swept along")


def test_bores_both_ways_leave_a_body_no_axis_sweeps_whole():
    s = _cut(_plate(), _cyl(-1, 30, 10, 6.0, 152, axis=(1, 0, 0)))
    s = _cut(s, _cyl(75, -1, 10, 6.0, 102, axis=(0, 1, 0)))
    pr = pp.read(pp.solids_of(s)[0])
    assert pr.filled_mm3 == 0.0 and not pr.sweepable and pr.kept_through


def test_a_sweeps_volume_is_measured_and_an_empty_or_wrong_one_is_refused():
    from meshpipeline.engines import plate_sweep as ps

    pr = pp.read(pp.solids_of(_box(0, 0, 0, 4, 2, 3))[0])
    grid = np.array([[x, y, z] for z in (0.0, 3.0) for y in (0.0, 2.0) for x in (0.0, 2.0, 4.0)], float)
    hexa = np.array([[0, 1, 4, 3, 6, 7, 10, 9]])
    penta = np.array([[1, 2, 5, 7, 8, 11], [1, 5, 4, 7, 11, 10]])
    whole = ps.Swept(xyz=grid, hexa=hexa, penta=penta, layers=[1])
    assert ps.volume(whole) == pytest.approx(24.0)
    assert ps.not_the_body(pr, whole) == ""
    half = ps.Swept(xyz=grid, hexa=hexa, penta=penta[:0], layers=[1])
    assert "-50.0% off" in ps.not_the_body(pr, half)
    assert "empty" in ps.not_the_body(pr, ps.Swept(xyz=grid[:0], hexa=hexa[:0], penta=penta[:0], layers=[1]))


def test_an_empty_section_mesh_never_gives_an_empty_body(tmp_path, monkeypatch):
    pytest.importorskip("gmsh")
    from meshpipeline.engines import model_build as mb
    from meshpipeline.engines import plate_sweep as ps

    def nothing(pr, work, **kw):
        return ps.Flat(xyz=np.zeros((0, 3)), quads=np.zeros((0, 4), int), trias=np.zeros((0, 3), int),
                       cell=np.zeros(0, int), level=pr.levels[0])

    monkeypatch.setattr(ps, "mesh_flat", nothing)
    solid = pp.solids_of(_box(0, 0, 0, 40, 30, 20))[0]
    m, rec = mb.build(None, tmp_path, solids=[solid], spec_raw={"bodies": {"Part_1": {"treatment": "solid_hex",
                                                                                      "size_mm": 5}}})
    r = rec["bodies"]["Part_1"]
    assert r["sweep_not_kept"]["rule"] == "PLAN-hex2" and "empty" in r["sweep_not_kept"]["why"]
    assert sum(len(b.conn) for b in m.blocks) > 0 and len(m.xyz) > 0


def test_the_bricks_and_tetrahedra_mesh_puts_a_ring_of_quads_round_a_bore_along_the_sweep(tmp_path):
    pytest.importorskip("gmsh")
    from meshpipeline.engines import plate_fallback as pf

    s = _cut(_box(0, 0, 0, 20, 40, 30), _cyl(-1, 20, 15, 6.0, 22, axis=(1, 0, 0)))
    solid = pp.solids_of(s)[0]
    got = pf.mesh_mixed(solid, None, tmp_path, size_mm=3.0)
    rec = got.record
    assert "fallback" not in rec and rec["hole_rings"]["holes"] == 1 and rec["hole_rings"]["caps_in_rows"] >= 4
    assert rec["mesh_volume_mm3"] == pytest.approx(rec["cad_volume_mm3"], rel=0.02) and rec["tetra"] == 0
    # every node within the ring's radius lies on the bore or on the ring's circle: one row of quads between
    rho = np.hypot(got.xyz[:, 1] - 20.0, got.xyz[:, 2] - 15.0)
    near = rho[rho < 9.0 + 1e-6]
    assert len(near) and np.all((np.abs(near - 6.0) < 1e-6) | (np.abs(near - 9.0) < 1e-6))
    end = np.abs(got.xyz[:, 0]) < 1e-9
    on_bore, on_ring = int((end & (np.abs(rho - 6.0) < 1e-6)).sum()), int((end & (np.abs(rho - 9.0) < 1e-6)).sum())
    assert on_bore == on_ring and on_bore % 4 == 0 and on_bore >= 8


def test_a_bore_with_no_room_gets_no_ring_and_still_meshes(tmp_path):
    pytest.importorskip("gmsh")
    from meshpipeline.engines import plate_fallback as pf

    s = _cut(_box(0, 0, 0, 20, 40, 14), _cyl(-1, 20, 7, 6.0, 22, axis=(1, 0, 0)))      # 1 mm above and below
    got = pf.mesh_mixed(pp.solids_of(s)[0], None, tmp_path, size_mm=3.0)
    assert "hole_rings" not in got.record
    assert got.record["mesh_volume_mm3"] == pytest.approx(got.record["cad_volume_mm3"], rel=0.03)


def test_a_blind_bore_too_big_to_be_a_tapped_hole_is_kept_and_swept_along():
    """PLAN-hex1: the real plate's two blind dia 14.3 x 60 bores (2% of the body each) were filled as tapped holes."""
    s = _cut(_plate(), _cyl(-1, 50, 10, 7.0, 61, axis=(1, 0, 0)))               # 60 deep, 3.1% of the body
    pr = pp.read(pp.solids_of(s)[0])
    assert pr.filled_mm3 == 0.0 and not pr.cross_holes
    assert np.allclose(np.abs(pr.axis), [1, 0, 0]) and pr.sweepable and len(pr.slabs) == 2
    assert pr.volume_mm3 == pytest.approx(150 * 100 * 20 - np.pi * 49.0 * 60.0, rel=1e-6)


def test_a_section_its_mesher_leaves_empty_is_meshed_plain_with_rings_and_swept_whole(tmp_path, monkeypatch):
    """PLAN-hex5 (+ PLAN-hex3 on the section): never an empty sweep, and an empty mesh kept on disk is not reused."""
    pytest.importorskip("gmsh")
    from types import SimpleNamespace

    from meshpipeline.engines import plate_sweep as ps
    from meshpipeline.engines.gmsh import shell_adapter as sa

    calls = []

    def nothing(work, **kw):
        calls.append(1)
        return SimpleNamespace(xyz=np.zeros((0, 3)), quads=[], trias=[], mid=[], notes=[]), {}

    monkeypatch.setattr(sa, "mesh_run", nothing)
    def no_rows(*a, **kw):                                  # (PLAN-hex6's layout is not what this test is about)
        raise ValueError("not laid out")

    monkeypatch.setattr(ps, "_flat_rows", no_rows)
    s = _plate()
    for y in (30.0, 70.0):
        s = _cut(s, _cyl(-1, y, 10, 5.0, 152, axis=(1, 0, 0)))
    pr = pp.read(pp.solids_of(s)[0])
    np.savez(tmp_path / "flat.npz", key="x", xyz=np.zeros((0, 3)), quads=np.zeros((0, 4), int),
             trias=np.zeros((0, 3), int), cell=np.zeros(0, int), notes=np.array([], dtype=str))
    flat = ps.mesh_flat(pr, tmp_path, size_mm=3.0)
    assert calls and len(flat.quads) > 50 and flat.applied["plain_section"]["rule"] == "PLAN-hex5"
    assert any("PLAN-hex5" in n for n in flat.notes) and any("2 round hole(s)" in n and "PLAN-hex3" in n
                                                             for n in flat.notes)
    # one row of quads between each bore and its ring: no node strictly between the two circles
    for y in (30.0, 70.0):
        rho = np.hypot(flat.xyz[:, 1] - y, flat.xyz[:, 2] - 10.0)
        near = rho[rho < 8.0 - 1e-6]
        assert len(near) >= 8 and np.all(np.abs(near - 5.0) < 1e-6)
    sw = ps.sweep(pr, flat, 3.0)
    assert ps.not_the_body(pr, sw) == "" and len(sw.hexa) > 1000
    again = ps.mesh_flat(pr, tmp_path, size_mm=3.0)                              # the mesh kept on disk is reused
    assert len(again.quads) == len(flat.quads) and len(calls) == 1


def test_the_whole_tetrahedra_mesh_is_never_empty(tmp_path, monkeypatch):
    """PLAN-hex4: gmsh left by a failed mesh gives the next one no element - made again afresh, then an error."""
    pytest.importorskip("gmsh")
    from meshpipeline.engines import plate_fallback as pf

    solid = pp.solids_of(_box(0, 0, 0, 20, 15, 10))[0]
    real, n = pf._collect, []

    def once_empty(gmsh, vols=None):
        n.append(1)
        return (np.zeros((0, 3)), {}, {}) if len(n) == 1 else real(gmsh, vols)

    monkeypatch.setattr(pf, "_collect", once_empty)
    got = pf.mesh_tets(solid, tmp_path, size_mm=5.0)
    assert len(n) == 2 and len(got.blocks["CTETRA"]) > 0
    monkeypatch.setattr(pf, "_collect", lambda gmsh, vols=None: (np.zeros((0, 3)), {}, {}))
    with pytest.raises(ValueError, match="no element"):
        pf.mesh_tets(solid, tmp_path, size_mm=5.0)


def test_a_bricks_and_tetrahedra_mesh_that_is_not_the_body_is_not_kept(tmp_path, monkeypatch):
    pytest.importorskip("gmsh")
    from meshpipeline.engines import plate_fallback as pf

    solid = pp.solids_of(_box(0, 0, 0, 20, 15, 10))[0]
    half = pf.Solid(xyz=np.zeros((8, 3)), blocks={"CHEXA": np.arange(8).reshape(1, 8)},
                    record={"cad_volume_mm3": 3000.0, "mesh_volume_mm3": 1500.0})
    monkeypatch.setattr(pf, "_mesh_mixed", lambda solid, work, size_mm: half)
    got = pf.mesh_mixed(solid, None, tmp_path, size_mm=5.0)
    assert "-50.0% off the body's" in got.record["fallback"] and len(got.blocks["CTETRA"]) > 0


def test_a_section_mesh_that_runs_across_a_blind_bores_floor_is_not_swept(tmp_path, monkeypatch):
    """PLAN-hex5: the section mesher gave the whole rectangle as one cell (no element on the bore's circle): swept,
    the blind bore is full of material. Such a mesh is not used - the section is meshed plain, cell by cell."""
    pytest.importorskip("gmsh")
    from types import SimpleNamespace

    from meshpipeline.engines import plate_sweep as ps
    from meshpipeline.engines.gmsh import shell_adapter as sa

    s = _cut(_plate(), _cyl(-1, 50, 10, 7.0, 61, axis=(1, 0, 0)))               # a blind bore along the sweep
    pr = pp.read(pp.solids_of(s)[0])
    assert len(pr.cells) >= 2

    def one_face(work, **kw):
        ys, zs = np.linspace(0.0, 100.0, 51), np.linspace(0.0, 20.0, 11)
        x = float(pr.origin @ pr.axis) + float(pr.levels[0])
        pts = pr.axis * x + np.array([[0.0, y, z] for z in zs for y in ys])
        quads = [[j * 51 + i, j * 51 + i + 1, (j + 1) * 51 + i + 1, (j + 1) * 51 + i]
                 for j in range(10) for i in range(50)]
        return SimpleNamespace(xyz=pts, quads=quads, trias=[], mid=["Mid_1"] * len(quads), notes=[]), {}

    monkeypatch.setattr(sa, "mesh_run", one_face)
    def no_rows(*a, **kw):                                  # (PLAN-hex6's layout is not what this test is about)
        raise ValueError("not laid out")

    monkeypatch.setattr(ps, "_flat_rows", no_rows)
    flat = ps.mesh_flat(pr, tmp_path, size_mm=2.0)
    assert "cells got no element" in flat.applied["plain_section"]["why"]
    sw = ps.sweep(pr, flat, 2.0)
    assert ps.not_the_body(pr, sw) == ""
    # the check itself: a mesh of the cells is kept, one that crosses a cell's edge is not
    assert ps.cells_lost(pr, flat) == ""
    moved = ps.Flat(xyz=flat.xyz, quads=flat.quads, trias=flat.trias, cell=np.zeros_like(flat.cell),
                    level=flat.level, notes=[], applied={})
    assert "cells got no element" in ps.cells_lost(pr, moved)
    swap = flat.cell.copy()
    swap[flat.cell == 1] = 0
    swap[np.flatnonzero(flat.cell == 0)[:3]] = 1
    crossed = ps.Flat(xyz=flat.xyz, quads=flat.quads, trias=flat.trias, cell=swap, level=flat.level, notes=[],
                      applied={})
    assert "lie across the edge of their cell" in ps.cells_lost(pr, crossed)


def _rows(tmp_path, monkeypatch, shape, size):
    """mesh_flat on a body whose section's quad mesher must not be run."""
    from meshpipeline.engines import plate_sweep as ps
    from meshpipeline.engines.gmsh import shell_adapter as sa

    def never(work, **kw):
        raise AssertionError("the section's quad mesher was run")

    monkeypatch.setattr(sa, "mesh_run", never)
    pr = pp.read(pp.solids_of(shape)[0])
    return ps, pr, ps.mesh_flat(pr, tmp_path, size_mm=size)


def _valence(flat):
    return np.bincount(flat.quads.ravel(), minlength=len(flat.xyz))


def test_a_rectangle_with_round_holes_is_laid_out_in_rows_with_one_ring_each(tmp_path, monkeypatch):
    """PLAN-hex6: no mesher on such a section - straight rows, ONE ring round each hole on the hole's own radial
    lines, no triangle, the rows square again a few cells away; swept, every element is a brick."""
    pytest.importorskip("gmsh")
    s = _box(0, 0, 0, 150, 160, 40)
    for y in (40.0, 120.0):
        s = _cut(s, _cyl(-1, y, 20, 5.0, 152, axis=(1, 0, 0)))
    ps, pr, flat = _rows(tmp_path, monkeypatch, s, 2.0)
    rec = flat.applied["rows_and_rings"]
    assert rec["rule"] == "PLAN-hex6" and len(flat.trias) == 0 and rec["worst_corner"] > 0.6
    assert [(r["layers"], r["to_edge"], r["disc"]) for r in rec["rings"]] == [(1, [], False)] * 2
    for r in rec["rings"]:
        assert r["cells_round"] % 4 == 0 and 12 <= r["cells_round"] <= 24
        assert r["width"][0] == pytest.approx(2.0) and r["width"][1] == pytest.approx(2.0)   # one round ring
    # the ring's nodes: on the hole's circle and on the ring's, in pairs on one radial line
    for y in (40.0, 120.0):
        d = np.linalg.norm(flat.xyz - (pr.origin + pr.axis * flat.level) - _in_plane(pr, y, 20.0), axis=1)
        inner, outer = np.flatnonzero(np.abs(d - 5.0) < 1e-6), np.flatnonzero(np.abs(d - 7.0) < 1e-6)
        assert len(inner) == len(outer) == rec["rings"][0]["cells_round"]
    # knots: 4 a hole at most (the ring's four corners), every other inner node has four elements
    inside = np.ones(len(flat.xyz), bool)
    edges = np.vstack([flat.quads[:, [k, (k + 1) % 4]] for k in range(4)])
    key, cnt = np.unique(np.sort(edges, axis=1), axis=0, return_counts=True)
    inside[np.unique(key[cnt == 1])] = False
    odd = int((_valence(flat)[inside] != 4).sum())
    assert odd <= 4 * 2
    sw = ps.sweep(pr, flat, 2.0)
    assert len(sw.penta) == 0 and len(sw.hexa) > 5000 and not ps.not_the_body(pr, sw)


def _in_plane(pr, y, z):
    """The point (any x, y, z) dropped on the section's plane through the prism's origin, from that origin."""
    p = np.array([0.0, y, z]) - pr.origin
    return p - pr.axis * float(p @ pr.axis)


def test_a_blind_bores_floor_is_laid_out_inside_its_ring_and_the_bore_stays_open(tmp_path, monkeypatch):
    """PLAN-hex6 with a round inner face: its circle keeps its ring, the face inside is rows and rings too, and the
    sweep leaves the bore empty (the volume is the body's)."""
    pytest.importorskip("gmsh")
    s = _cut(_box(0, 0, 0, 150, 100, 30), _cyl(-1, 50, 15, 7.0, 61, axis=(1, 0, 0)))
    ps, pr, flat = _rows(tmp_path, monkeypatch, s, 2.0)
    rec = flat.applied["rows_and_rings"]
    assert [r["disc"] for r in rec["rings"]] == [True] and len(flat.trias) == 0
    assert set(flat.cell.tolist()) == set(range(len(pr.cells))) and not ps.cells_lost(pr, flat)
    sw = ps.sweep(pr, flat, 2.0)
    assert len(sw.penta) == 0 and not ps.not_the_body(pr, sw)
    assert abs(ps.volume(sw) - pr.volume_mm3) < 0.01 * pr.volume_mm3


def test_a_hole_with_no_room_for_rows_past_it_has_its_ring_run_to_the_edge(tmp_path, monkeypatch):
    """PLAN-hex6: a hole 71% of the section's height - the ring runs out to both edges, cut into layers of about one
    element, still no triangle."""
    pytest.importorskip("gmsh")
    s = _plate()
    for y in (30.0, 70.0):
        s = _cut(s, _cyl(-1, y, 10, 7.15, 152, axis=(1, 0, 0)))
    ps, pr, flat = _rows(tmp_path, monkeypatch, s, 2.0)
    rec = flat.applied["rows_and_rings"]
    assert len(flat.trias) == 0 and rec["worst_corner"] > 0.5
    for r in rec["rings"]:
        assert len(r["to_edge"]) == 2 and r["layers"] == 2
    sw = ps.sweep(pr, flat, 2.0)
    assert len(sw.penta) == 0 and not ps.not_the_body(pr, sw)


def test_a_section_that_is_no_rectangle_with_round_holes_goes_to_the_mesher(tmp_path, monkeypatch):
    """PLAN-hex6 / PLAN-hex7 are for sections of rectangles with round holes: a section with a slanted edge is
    meshed as before; one with a rectangular window is laid out in rows, the window its own cell between step lines (PLAN-hex7)."""
    pytest.importorskip("gmsh")
    from meshpipeline.engines import plate_ring_grid as rg
    from meshpipeline.engines import plate_sweep as ps

    with pytest.raises(rg.NoLayout):
        rg.mesh((0, 40, 0, 20), [rg.Circle(20, 2.4, 2.0)], 2.0)            # a hole nearly on the edge (under a
        #                                                                     quarter of an element, PLAN-hex27): no ring
    with pytest.raises(rg.NoLayout):
        rg.mesh((0, 40, 0, 20), [rg.Circle(17, 10, 3.0), rg.Circle(23.5, 10, 3.0)], 2.0)   # two holes too near
    s = _cut(_plate(), _box(-1, 40, 8, 152, 20, 4))                   # a rectangular window through the plate
    pr = pp.read(pp.solids_of(s)[0])
    pp.write_cells(pr, tmp_path / "cells.brep", level=pr.levels[0])
    flat = ps._flat_rows(pr, tmp_path, 2.0, pr.levels[0])
    assert any("PLAN-hex7" in n for n in flat.notes) and len(flat.trias) == 0
    rec = flat.applied["rows_and_rings"]
    assert rec["steps"] != [0, 0] and rec["worst_corner"] > 0.5          # (the window: a cell of other heights)
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.gp import gp_Pnt, gp_Vec

    poly = BRepBuilderAPI_MakePolygon()
    for y, z in ((0, 0), (100, 0), (100, 12), (80, 20), (0, 20)):       # a corner cut off at a slant
        poly.Add(gp_Pnt(0, y, z))
    poly.Close()
    slant = BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(poly.Wire()).Face(), gp_Vec(150, 0, 0)).Shape()
    pr = pp.read(pp.solids_of(slant)[0], axis=(1.0, 0.0, 0.0))
    (tmp_path / "s").mkdir()
    pp.write_cells(pr, tmp_path / "s" / "cells.brep", level=pr.levels[0])
    with pytest.raises(rg.NoLayout):
        ps._flat_rows(pr, tmp_path / "s", 2.0, pr.levels[0])
