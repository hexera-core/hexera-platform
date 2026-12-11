# Responsibility: Pin PLAN-hex1 and PLAN-hex2 (11 Dec): the prism reading never fills a hole that goes right through the body - it sweeps along the holes when that keeps everything, keeps filling a blind tapped hole in a plate's edge, and leaves a body no axis sweeps as not a prism stack; a sweep that is empty or not the body's volume is never delivered (the bricks-and-tetrahedra mesh is); and that mesh puts a ring of quads round a round hole along the sweep when there is room (PLAN-hex3).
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
