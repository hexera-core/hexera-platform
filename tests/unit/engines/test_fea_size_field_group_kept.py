"""TIME-23: one sizing keeps each zone group's distance per cube, as it keeps the whole surface's (a sizing's passes
count the same cubes against mostly the same triangle sets: a 2,128-face assembly took 24 counts and 29 minutes) -
with the same histograms, plans and estimates to the bit.

- a sizing's passes give the same histograms with the group distances kept and not, and the later passes measure
  far fewer points;
- the same on counting processes (each cube goes to the same worker every pass), and with the cap hit;
- a capped corner's kept "farther than that" answers only a search no farther than the one that found it;
- a cube's need capped by its parent's face size, and a parent's distance as a floor, give the same histograms;
- the plan and its estimate on real parts are the same with the kept distances off.
"""
from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("OCP.BRepPrimAPI")
gmsh = pytest.importorskip("gmsh")
pytest.importorskip("vtkmodules.vtkFiltersCore")

from tests import fea_fixtures as fx  # noqa: E402
from tests.unit.engines.test_fea_signed_kept import KW, _passes  # noqa: E402
from tests.unit.engines.test_fea_size_field_tiles import _many, _same, _stage  # noqa: E402

from meshpipeline.engines import fea_driver as FD  # noqa: E402
from meshpipeline.engines import fea_size_field as SF  # noqa: E402


def _sizing(surf, passes, monkeypatch, **kw) -> tuple[list[SF.Histogram], list[int]]:
    """The passes counted in one sizing; the points measured against a zone group's triangles, pass by pass."""
    measured = [0]
    call = SF._Distance.__call__

    def counted(self, p):
        if self.memo is not None and getattr(self, "_group", True):
            measured[0] += len(p)
        return call(self, p)

    monkeypatch.setattr(SF._Distance, "__call__", counted)
    per: list[int] = []
    hists = []
    with SF.sizing():
        for z in passes:
            field = SF.SizeField(surf, z, growth=1.25)
            field.solid._group = False
            before = measured[0]
            hists.append(field.histogram(**{**KW, **kw}))
            per.append(measured[0] - before)
    monkeypatch.setattr(SF._Distance, "__call__", call)
    return hists, per


def test_a_sizings_passes_read_the_kept_group_distances_with_the_same_histograms(monkeypatch):
    surf, zones = _many(6)
    passes = _passes(zones)
    kept, per_kept = _sizing(surf, passes, monkeypatch)
    monkeypatch.setattr(SF, "GROUP_KEEP_CUBES", 0)
    every, per_every = _sizing(surf, passes, monkeypatch)
    for a, b in zip(kept, every, strict=True):
        _same(a, b)
    assert 0 < per_kept[0] <= per_every[0]          # (the first pass too measures less: the parent cap)
    assert sum(per_kept[1:]) < 0.5 * sum(per_every[1:]), (per_kept, per_every)


@pytest.mark.parametrize("cap", [None, 20_000])
def test_on_counting_processes_and_with_the_cap_hit_the_histograms_are_the_same(cap, monkeypatch):
    surf, zones = _many(6)
    passes = _passes(zones)
    monkeypatch.setattr(SF, "PARALLEL_MIN_POINTS", 2000)
    if cap is not None:
        monkeypatch.setattr(SF, "GROUP_KEEP_CUBES", cap)
    pooled, _ = _sizing(surf, passes, monkeypatch, workers=3)
    alone = [SF.SizeField(surf, z, growth=1.25).histogram(**KW) for z in passes]
    for a, b in zip(pooled, alone, strict=True):
        _same(a, b)


def test_a_kept_capped_corner_answers_only_as_far_as_it_was_searched():
    surf, zones = _many(4)
    field = SF.SizeField(surf, zones, growth=1.25)
    g = next(g for g in field.groups if g.edges is not None)
    rng = np.random.default_rng(2)
    lo, hi = field.xyz.min(axis=0), field.xyz.max(axis=0)
    p = lo + rng.random((5_000, 3)) * (hi - lo)
    keys = np.arange(len(p), dtype=np.int64)
    at = ("test", 0)
    near = field._edges_kept(g, p, 1e-3, keys, at)
    assert np.isinf(near).any() and np.isfinite(near).any()
    assert np.array_equal(near, g.edges(p, 1e-3))
    # a farther search finds what the near one could not: never the kept inf
    far = field._edges_kept(g, p, np.inf, keys, at)
    assert np.array_equal(far, g.edges(p)) and np.isfinite(far).all()
    # a nearer search reads the exact distances back (past its own limit they change no size: _edges_kept)
    assert np.array_equal(field._edges_kept(g, p, 0.5e-3, keys, at), far)


@pytest.mark.parametrize("name", ["bracket", "touching_blocks", "drilled_plates"])
def test_the_plan_and_its_estimate_are_the_same_with_the_kept_group_distances_off(name, tmp_path, monkeypatch):
    shape = fx.drilled_plates(4) if name == "drilled_plates" else getattr(fx, name)()
    record, surface, diag = FD.measure_staged(_stage(shape, tmp_path / name))
    monkeypatch.setattr(SF, "plan_workers", lambda: 1)       # in this process, so the switch below reaches it
    full = FD.make_plan(record, surface, diag)
    cap = max(1000, int(full["estimate"]["elements"] / 3)) if isinstance(full.get("estimate"), dict) else None
    kept = FD.choose_plan(record, surface, diag, cap=cap)
    monkeypatch.setattr(SF, "GROUP_KEEP_CUBES", 0)
    every = FD.choose_plan(record, surface, diag, cap=cap)
    assert kept == every


@pytest.mark.parametrize("workers", [1, 3])
def test_a_cubes_need_capped_by_its_parents_gives_the_same_histograms_and_measures_less(workers, monkeypatch):
    """TIME-23: a cube's need is no more than its parent's face size plus (growth - 1) x their centres' distance, so
    groups whose floor is past that are left out - the same histograms, fewer points measured."""
    surf, zones = _many(6)
    passes = _passes(zones)
    monkeypatch.setattr(SF, "PARALLEL_MIN_POINTS", 2000)
    capped, per_capped = _sizing(surf, passes, monkeypatch, workers=workers)
    monkeypatch.setattr(SF, "CAP_FROM_PARENT", False)
    plain, per_plain = _sizing(surf, passes, monkeypatch, workers=workers)
    for a, b in zip(capped, plain, strict=True):
        _same(a, b)
    if workers == 1:
        assert per_capped[0] < 0.8 * per_plain[0], (per_capped, per_plain)


def test_with_the_parents_floors_kept_the_histograms_are_the_same(monkeypatch):
    surf, zones = _many(6)
    passes = _passes(zones)
    monkeypatch.setattr(SF, "KEEP_FLOORS", True)
    kept, _ = _sizing(surf, passes, monkeypatch)
    monkeypatch.setattr(SF, "KEEP_FLOORS", False)
    monkeypatch.setattr(SF, "CAP_FROM_PARENT", False)
    plain, _ = _sizing(surf, passes, monkeypatch)
    for a, b in zip(kept, plain, strict=True):
        _same(a, b)
