"""SHMESH-12g: the sliver merge never costs the mesh."""
import numpy as np

from meshpipeline.engines.gmsh import shell_adapter as sa


def _grid(n: int, h: float):
    xs = np.arange(n + 1) * h
    xyz = np.array([[x, y, 0.0] for y in xs for x in xs])
    Q = np.array([[j * (n + 1) + i, j * (n + 1) + i + 1, (j + 1) * (n + 1) + i + 1, (j + 1) * (n + 1) + i]
                  for j in range(n) for i in range(n)])
    return xyz, Q


def test_the_sliver_floor_is_never_above_the_elements_own_size():
    rows = [{"wall_mm": 150.0, "size_mm": 2.0}, {"wall_mm": 2.0, "size_mm": 4.0}, {"wall_mm": 3.0}]
    lim = sa._sliver_limits(rows, 1.0, 1.0)
    assert lim[0] == 2.0                                  # a wall far thicker than the elements: the size rules
    assert lim[1] == sa.plan_rules.FLOOR_WALLS * 2.0      # a thin wall: as before
    assert lim[2] == sa.plan_rules.FLOOR_WALLS * 3.0      # no size known: as before


def test_a_fine_mesh_on_a_thick_wall_keeps_its_elements():
    xyz, Q = _grid(6, 2.0)
    T = np.zeros((0, 3), dtype=np.int64)
    faces = [0] * len(Q)
    lim = sa._sliver_limits([{"wall_mm": 150.0, "size_mm": 2.0}], 1.0, 1.0)
    q2, t2, _fq, _ft, merged = sa._merge_slivers(xyz, Q, T, faces, [], lim, frozenset())
    assert len(q2) == len(Q) and len(t2) == 0 and merged == 0


def test_a_merge_that_would_take_most_of_the_mesh_is_left_out():
    xyz, Q = _grid(6, 2.0)
    T = np.zeros((0, 3), dtype=np.int64)
    faces = [0] * len(Q)
    q2, t2, fq, _ft, merged = sa._merge_slivers(xyz, Q, T, faces, [], np.array([75.0]), frozenset())
    assert len(q2) == len(Q) and len(fq) == len(Q) and len(t2) == 0 and merged == 0


def test_a_real_sliver_is_still_merged():
    xyz, Q = _grid(6, 2.0)
    xyz = xyz.copy()
    xyz[xyz[:, 0] > 5.0, 0] -= 1.9                        # one column of cells 0.1 wide: a sliver
    T = np.zeros((0, 3), dtype=np.int64)
    lim = sa._sliver_limits([{"wall_mm": 150.0, "size_mm": 2.0}], 1.0, 1.0)
    q2, t2, _fq, _ft, merged = sa._merge_slivers(xyz, Q, T, [0] * len(Q), [], lim, frozenset())
    assert merged == 7 and len(q2) == len(Q) - 6 and len(t2) == 0
