"""SHMESH-168: a hole the mesh keeps open must keep its CAD line and size."""
from __future__ import annotations

import numpy as np

from meshpipeline.engines import shell_mesh as SM


def _ring(n: int = 12, r: float = 3.0, inner=None) -> SM.ShellMesh:
    """One row of quads between an n-gon hole of radius r (nodes 0..n-1) and an n-gon of radius 2r."""
    a = 2 * np.pi * np.arange(n) / n
    hole = np.column_stack([r * np.cos(a), r * np.sin(a), np.zeros(n)]) if inner is None else inner
    out = np.column_stack([2 * r * np.cos(a), 2 * r * np.sin(a), np.zeros(n)])
    xyz = np.vstack([hole, out])
    q = np.array([[i, (i + 1) % n, n + (i + 1) % n, n + i] for i in range(n)], dtype=np.int64)
    return SM.ShellMesh(xyz=xyz, quads=q, trias=np.zeros((0, 3), dtype=np.int64), wall=np.ones(n),
                        mid=["Mid_1"] * n, part=["Part_1"] * n)


def _rim(r: float = 3.0) -> list[np.ndarray]:
    a = np.linspace(0.0, 2 * np.pi, 200)
    return [np.column_stack([r * np.cos(a), r * np.sin(a), np.zeros(len(a))])]


def test_a_hole_on_its_line_passes_and_its_chords_sag_is_allowed():
    assert SM.rims_off(_ring(), [_rim()]) == []
    assert SM.rims_off(_ring(n=6), [_rim()]) == []          # (six chords: each sags 0.4 mm inside a 3 mm radius)


def test_a_node_pulled_off_the_hole_is_a_wrong_part():
    m = _ring()
    m.xyz[0, 0] += 1.2                                       # (a rim node pushed 1.2 mm out: a spike in the hole)
    off = SM.rims_off(m, [_rim()])
    assert [i for i, _s in off] == [0]


def test_a_hole_made_smaller_or_lost_is_a_wrong_part():
    a = 2 * np.pi * np.arange(12) / 12
    small = np.column_stack([2.4 * np.cos(a), 2.4 * np.sin(a), np.zeros(12)])
    assert [i for i, _s in SM.rims_off(_ring(inner=small), [_rim()])] == [0]
    # a rim with no free edge on it at all (the hole meshed over) is off too, unless the lost check had it already
    far = [_rim()[0] + [50.0, 0.0, 0.0]]
    assert SM.rims_off(_ring(), far) == [(0, 1.0)]
    assert SM.rims_off(_ring(), far, skip={0}) == []
