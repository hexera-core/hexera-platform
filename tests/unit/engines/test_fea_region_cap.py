# Responsibility: ONE LOCAL CHANGE NEVER RUNS AWAY (19 Dec lab plate study, 12 mm level: remesh_size 0.05 mm on a 30 mm
#   long, 0.02 mm high sliver face asked for some 13 M tetrahedra; gmsh worked 20 minutes without a log line until the
#   build was stopped as stalled, and the family's round waited on it). A size that would make more elements than one
#   local change may is built at the finest size that fits and said, or refused before the mesher starts.
# Boundaries: a small tetrahedral block with no CAD; the re-mesh itself (gmsh) is stood in for.
from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from meshpipeline.engines.gmsh import fea_region_tools as RT


def _block(n: int = 6, h_m: float = 0.005):
    """An n x n x n block of cubes h_m on a side, each cut into 6 tetrahedra (metres, as the tools work)."""
    g = np.arange(n + 1) * h_m
    X = np.array([[x, y, z] for x in g for y in g for z in g])
    idx = lambda i, j, k: (i * (n + 1) + j) * (n + 1) + k  # noqa: E731
    tets = []
    for i in range(n):
        for j in range(n):
            for k in range(n):
                c = [idx(i + a, j + b, k + d) for a in (0, 1) for b in (0, 1) for d in (0, 1)]
                tets += [[c[0], c[1], c[3], c[7]], [c[0], c[1], c[5], c[7]], [c[0], c[4], c[5], c[7]],
                         [c[0], c[2], c[3], c[7]], [c[0], c[2], c[6], c[7]], [c[0], c[4], c[6], c[7]]]
    return SimpleNamespace(node_ids=np.arange(1, len(X) + 1), elements=np.array(tets) + 1, xyz=X, faces={},
                           element_nodes=None)


def test_a_local_change_may_make_ten_times_the_mesh_at_least_100000_at_most_2_m():
    m = _block()
    assert RT.region_cap(m) == RT.REGION_ELEMENTS_MIN
    big = SimpleNamespace(elements=np.zeros((500_000, 4)))
    assert RT.region_cap(big) == RT.REGION_ELEMENTS_MAX
    assert RT.region_cap(m, typed=True) == 20_000_000


def test_what_an_area_asks_is_its_volume_over_the_size_cubed():
    m = _block()
    rows = np.arange(len(m.elements))
    vol = 0.03 ** 3
    assert np.isclose(RT.region_asks(m, rows, 0.001), vol / 1e-9 * RT.TETS_PER_CUBE)


def test_a_fill_that_would_run_away_is_refused_before_the_mesher_starts():
    m = _block()
    rows = np.arange(36)
    got = RT._rebuild(m, None, rows, target_m=0.00005, mode="finer", core_rows=rows, surface=True, optimise=True)
    assert isinstance(got, str) and "more than the 100,000 one local change may make" in got and "fits" in got


def test_remesh_size_asked_past_the_cap_is_built_at_the_finest_size_that_fits_and_said(monkeypatch):
    """The lab case: 0.05 mm asked where it would make millions; built at the finest size that fits, said."""
    m = _block()
    seen = {}

    def run(mesh, cad, rows, *, target_m, asked_words, **kw):
        seen["target"], seen["words"] = target_m, asked_words
        return RT.ToolResult(True, mesh, note=asked_words)
    monkeypatch.setattr(RT, "_run", run)
    monkeypatch.setattr(RT, "_hold_at", lambda mesh, rows, mode="finer": 0.0)
    monkeypatch.setattr(RT, "with_room", lambda mesh, region, size: region)
    monkeypatch.setattr(RT, "_mend", lambda mesh0, cad, res, hold: res)
    monkeypatch.setattr(RT, "_new_worst", lambda res: 1.0)
    region = RT.Region(frozenset(range(36)))
    got = RT.apply_tool(m, None, "remesh_size", {"region": region, "size_mm": 0.05})
    assert got.ok, got.note
    asks = RT.region_asks(m, np.arange(36), seen["target"])
    assert asks <= RT.REGION_ELEMENTS_MIN and asks > 0.9 * RT.REGION_ELEMENTS_MIN
    assert "0.05 mm asked; that would make about" in seen["words"] and "the finest that fits" in seen["words"]
    # a size that fits is built as asked
    got = RT.apply_tool(m, None, "remesh_size", {"region": region, "size_mm": 2.0})
    assert seen["target"] == 0.002 and "finest that fits" not in seen["words"]
