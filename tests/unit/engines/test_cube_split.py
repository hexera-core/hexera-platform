"""Cubes of a hex core cut into eight in place, as the octree would (engines/bodyfit/cube_split.py, rework part 6)."""
from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("gmsh")

from tests.unit.engines.test_local_rework import _hex_grid, _valid  # noqa: E402

from meshpipeline.engines import cfd_cell_measures as CM  # noqa: E402
from meshpipeline.engines.bodyfit import cube_split as CS  # noqa: E402
from meshpipeline.engines.bodyfit import local_rework as LR  # noqa: E402
from meshpipeline.engines.bodyfit.hexcore_block import read_boundary  # noqa: E402

_GOOD = ("positive", "closed", "pointing", "upper", "unique_faces")


def _grid(tmp_path, n=6):
    _hex_grid(tmp_path, n=n)
    m = CM.read(tmp_path)
    vol, cc = CM.volumes_and_centres(m)
    return m, read_boundary(tmp_path / "constant" / "polyMesh"), np.cbrt(vol), cc


def _write_and_check(tmp_path, M):
    pm = tmp_path / "constant" / "polyMesh"
    for f in pm.iterdir():
        f.unlink()
    LR.write(pm, M)
    return _valid(tmp_path)


def test_every_cube_of_a_grid_is_a_box_and_none_has_a_triangle(tmp_path):
    m, _p, _h, _c = _grid(tmp_path, n=3)
    B = CS.boxes(m, np.arange(27))
    assert B["ok"].all()
    assert not CS.triangle_cells(m).any()


def test_one_step_cuts_each_cube_into_eight_and_keeps_every_other_cell(tmp_path):
    m, pats, h, cc = _grid(tmp_path)
    before = _valid(tmp_path)
    lvl = np.zeros(216, np.int64)
    mid = np.flatnonzero(np.all((cc > 0.02) & (cc < 0.04), axis=1))          # the 2 x 2 x 2 cubes in the middle
    lvl[mid] = 1
    M = CS.split(m, pats, lvl, h)
    assert M["n_cells"] == 216 + 7 * len(mid)
    o2n = M["old_to_new"]
    kept = np.setdiff1d(np.arange(216), mid)
    s0, v0 = LR.cell_signatures(m, kept, h ** 3)
    mm = CS.as_read(M)
    vol1, _ = CM.volumes_and_centres(mm)
    had = np.zeros(len(mm["points"]), bool)
    had[:len(m["points"])] = True
    s1, v1 = LR.cell_signatures(mm, o2n[kept], vol1, points=had)
    assert np.allclose(s0, s1) and np.allclose(v0, v1)                       # the same cells, same volumes
    after = _write_and_check(tmp_path, M)
    assert all(after[k] for k in _GOOD), after
    assert after["volume"] == pytest.approx(before["volume"], rel=1e-12)
    new = np.cbrt(vol1[M["new_cells"]])
    assert np.allclose(new, 0.005)                                          # 10 mm cubes -> 5 mm cubes


def test_two_steps_go_one_size_class_at_a_time_and_stay_two_to_one(tmp_path):
    m, pats, h, cc = _grid(tmp_path, n=8)
    lvl = np.zeros(512, np.int64)
    d = np.abs(cc - 0.04).max(axis=1)
    lvl[d < 0.02] = 1                                                        # a 4 x 4 x 4 block one step finer
    lvl[d < 0.01] = 2                                                        # its middle 2 x 2 x 2 two steps
    M = CS.split(m, pats, lvl, h)
    assert M["passes"] == 2
    mm = CS.as_read(M)
    vol, _ = CM.volumes_and_centres(mm)
    s = np.cbrt(vol)
    assert sorted(np.unique(np.round(s * 1000, 3))) == [2.5, 5.0, 10.0]
    ni = len(mm["neighbour"])
    r = np.maximum(s[mm["owner"][:ni]] / s[mm["neighbour"]], s[mm["neighbour"]] / s[mm["owner"][:ni]])
    assert r.max() == pytest.approx(2.0)
    assert all(_write_and_check(tmp_path, M)[k] for k in _GOOD)


def test_the_plan_never_cuts_the_area_rim_or_beyond_two_to_one(tmp_path):
    m, _p, h, cc = _grid(tmp_path, n=8)
    area = np.abs(cc - 0.04).max(axis=1) < 0.03                              # 6 x 6 x 6
    want = np.full(512, 3, np.int64)
    lvl = CS.plan_levels(m, area, ~area, want, h, area, np.zeros(512, bool))
    assert lvl[~area].max() == 0
    rim = area & (np.abs(cc - 0.04).max(axis=1) > 0.02)
    assert lvl[rim].max() == 0 and lvl[area].max() >= 1


def test_a_finer_size_over_cubes_cuts_them_and_leaves_no_tetrahedra(tmp_path):
    _hex_grid(tmp_path)
    before = _valid(tmp_path)
    rec = LR.rework(tmp_path, {"box": [10, 10, 10, 70, 70, 70]}, "remesh_size", {"size_mm": 5.0})
    assert rec["ok"] and rec["changed"], rec.get("why")
    assert rec["cubes"]["cut"] > 0 and rec["outside"]["cells_changed_outside"] == 0
    after = _valid(tmp_path)
    assert all(after[k] for k in _GOOD), after
    assert after["volume"] == pytest.approx(before["volume"], rel=1e-9)
    kind = CM.kind_of_cells(CM.read(tmp_path))
    assert int((kind == LR.TET).sum()) == 0
    assert after["cells"] == 512 + 7 * rec["cubes"]["cut"]
    assert rec["edge"]["after"]["size_ratio_max"] <= 2.0 + 1e-6
