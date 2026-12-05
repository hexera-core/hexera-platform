"""INT-tmp12: the flood leak test is never coarser than the openings it is closed at, and a leak always has a place and a
width (cad/leak_grid, through cad/inside_space.leak_test). Synthetic shapes only (millimetres)."""
from __future__ import annotations

import math

import numpy as np

from meshpipeline.cad import inside_space as IS
from meshpipeline.cad import leak_grid as LG


def _quad(a, b, c, d):
    return [[a, b, c], [a, c, d]]


def _box(lo, hi, skip=()):
    x0, y0, z0 = lo
    x1, y1, z1 = hi
    P = {k: np.array(v, float) for k, v in {
        "a": (x0, y0, z0), "b": (x1, y0, z0), "c": (x1, y1, z0), "d": (x0, y1, z0),
        "e": (x0, y0, z1), "f": (x1, y0, z1), "g": (x1, y1, z1), "h": (x0, y1, z1)}.items()}
    faces = {"bottom": "adcb", "top": "efgh", "y0": "abfe", "y1": "dhgc", "x0": "aehd", "x1": "bcgf"}
    T: list = []
    for name, q in faces.items():
        if name not in skip:
            T += _quad(*[P[ch] for ch in q])
    return T


def _plate_with_hole(z, outer, inner):
    (X0, Y0), (X1, Y1) = outer
    (x0, y0), (x1, y1) = inner
    p = lambda x, y: np.array([x, y, z], float)  # noqa: E731
    return (_quad(p(X0, Y0), p(x0, Y0), p(x0, Y1), p(X0, Y1)) + _quad(p(x1, Y0), p(X1, Y0), p(X1, Y1), p(x1, Y1))
            + _quad(p(x0, Y0), p(x1, Y0), p(x1, y0), p(x0, y0)) + _quad(p(x0, y1), p(x1, y1), p(x1, Y1), p(x0, Y1)))


def _vf(T):
    V, inv = np.unique(np.asarray(T, float).reshape(-1, 3), axis=0, return_inverse=True)
    return V, inv.reshape(-1, 3)


def _long_duct_small_outlet():
    """A 9 m duct (400 x 400 mm) with a 25.4 x 38.1 mm outlet stub 60 mm long under it, closed by its lid."""
    T = _box((0, 0, 0), (9000, 400, 400), skip=("bottom",))
    sx0, sx1, sy0, sy1 = 5600.0, 5625.4, 181.0, 219.1
    T += _plate_with_hole(0.0, ((0, 0), (9000, 400)), ((sx0, sy0), (sx1, sy1)))
    stub = _box((sx0, sy0, -60), (sx1, sy1, 0), skip=("top",))
    T = np.asarray(T + stub, float)
    lids = np.zeros(len(T), bool)
    lids[len(T) - len(stub): len(T) - len(stub) + 2] = True          # the stub's bottom is the outlet's lid
    V, F = _vf(T)
    return V, F, lids


def test_coarse_grid_finds_no_false_leak_at_a_small_outlets_mouth():
    V, F, lids = _long_duct_small_outlet()
    seed = np.array([5612.7, 200.0, -51.0])                         # in the outlet, 9 mm inside its lid
    # the defect: the old test's seed cube held the lid, and the free cube nearest it by count was outside
    old, old_facts = IS._leak_test_cubes(V, F, seed, cells=200_000)
    assert old is not None and old_facts.get("seed_in_wall") and math.isinf(old.width)
    assert float(np.linalg.norm(old.point - np.array([5612.7, 200.0, -60.0]))) < 60.0   # "at the outlet's mouth"
    leak, facts = IS.leak_test(V, F, seed, cells=200_000, lids=lids)
    assert leak is None and facts["sealed"] is True
    assert facts["rule"] == LG.RULE and facts["windows"] >= 1
    # the cubes round the lid are no wider than a quarter of its narrower side
    assert facts["finest_m"] <= 25.4 / LG.LID_CUBES + 1e-9


def test_coarse_grid_from_the_main_passage_is_sealed_too():
    V, F, lids = _long_duct_small_outlet()
    leak, facts = IS.leak_test(V, F, np.array([4500.0, 200.0, 200.0]), cells=20_000, lids=lids)
    assert leak is None and facts["sealed"] is True


def _duct_with_slot():
    T = _box((0, 0, 0), (9000, 400, 400), skip=("y0",))
    p = lambda x, z: np.array([x, 0.0, z])  # noqa: E731
    T += _quad(p(0, 0), p(3000, 0), p(3000, 400), p(0, 400)) + _quad(p(3060, 0), p(9000, 0), p(9000, 400), p(3060, 400))
    T += _quad(p(3000, 0), p(3060, 0), p(3060, 100), p(3000, 100)) + _quad(p(3000, 300), p(3060, 300), p(3060, 400),
                                                                           p(3000, 400))
    return _vf(T)


def test_a_real_leak_comes_back_with_its_place_and_width():
    V, F = _duct_with_slot()                                          # a 60 x 200 mm slot in a side wall
    for cells in (200_000, 2_000_000):
        leak, facts = IS.leak_test(V, F, np.array([4500.0, 200.0, 200.0]), cells=cells)
        assert leak is not None and facts["sealed"] is False
        assert math.isfinite(leak.width) and 45.0 <= leak.width <= 75.0
        assert float(np.linalg.norm(leak.point - np.array([3030.0, 0.0, 200.0]))) < 30.0
        assert 150.0 <= leak.passage <= 210.0                         # the duct's half-width beside it
        assert facts.get("refined")                                   # measured again on finer cubes


def test_a_wide_missing_wall_is_a_wide_way_out_with_a_width():
    T = _box((0, 0, 0), (2000, 400, 400), skip=("x1",))               # the whole end left open
    V, F = _vf(T)
    leak, facts = IS.leak_test(V, F, np.array([500.0, 200.0, 200.0]), cells=200_000)
    assert leak is not None and math.isfinite(leak.width) and leak.width >= 300.0
    assert facts.get("wide") is True
    assert leak.point[0] > 1800.0


def test_a_seed_in_a_wall_cube_starts_on_its_own_side():
    V, F = _vf(_box((0, 0, 0), (1000, 100, 100)))
    T = V[F]
    seed = np.array([500.0, 50.0, 1.0])                               # 1 mm off the floor, inside
    assert LG.clearance(seed, T) == 1.0
    leak, facts = IS.leak_test(V, F, seed, cells=20_000)
    assert leak is None and facts["sealed"] is True
    assert LG.crosses(seed, np.array([500.0, 50.0, -5.0]), T, T.min(axis=1), T.max(axis=1))
    assert not LG.crosses(seed, np.array([500.0, 50.0, 5.0]), T, T.min(axis=1), T.max(axis=1))
