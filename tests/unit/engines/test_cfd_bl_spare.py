# Responsibility: Verify CFDREQ-41 - a laminar resolved stack on our own reading of the wall is planned for
# BL_SPARE_CELLS more cells across its boundary layer than the row needs, in the same stack depth; layers the user typed
# get no spare; the CFDREQ-22 row's own bar is unchanged; the CFDREQ-40 edge level reads the same depth.
# Boundaries: pure over dictionary text; no mesher is run.
from __future__ import annotations

import re

import pytest
from tests.unit.engines.test_cfd_edge_level import EDGES, WC
from tests.unit.engines.test_cfd_external_wall import SHM, _ask

from meshpipeline.engines import cfd_requirements as CR


def _num(text: str, key: str) -> float | None:
    m = re.search(rf"\b{key}\s+([-+0-9.eE]+)\s*;", text)
    return float(m.group(1)) if m else None


def test_the_row_keeps_its_bar():
    assert CR.BL_CELLS == 10 and CR.BL_CELLS_MET == 9.5 and CR.BL_WALL_SHARE == 80.0 and CR.BL_SPARE_CELLS == 2


def test_the_spare_is_more_thinner_layers_in_the_same_depth():
    # a 1.7 mm laminar layer on 2 mm wall cells (abc 00044643's plan): 10 layers fill it for 10 cells across; the spare
    # is 12 layers filling the same depth
    n0, f0, a0 = CR.laminar_stack(0.001697, 0.001984, 1.2)
    n, f, a = CR.laminar_stack(0.001697, 0.001984, 1.2, n_max=12, target=12)
    assert (n0, round(a0, 6)) == (10, 10.0) and (n, round(a, 6)) == (12, 12.0)
    assert CR.stack_height(f, 1.2, n) == pytest.approx(CR.stack_height(f0, 1.2, n0), rel=1e-6)
    # a stack one layer short of the spare still holds the row's 10 cells
    assert CR.cells_across(f, 1.2, n - 2, 0.001984, 0.001697) >= CR.BL_CELLS_MET


def test_the_plan_carries_the_spare_and_the_edges_read_the_same_depth():
    ask = _ask("10 m/s", 0.06)
    out = CR.snappy_dict(ask, EDGES + SHM, wall_cell_m=WC, relative_ok=True, relative_now=False)
    n = int(_num(out, "nSurfaceLayers"))
    first = _num(out, "firstLayerThickness")
    assert n == CR.BL_CELLS + CR.BL_SPARE_CELLS and ask.fallback["spare_cells"] == CR.BL_SPARE_CELLS
    assert CR.cells_across(first, 1.2, n, WC, ask.fallback["bl_delta_m"]) == pytest.approx(12.0, abs=1e-3)
    # the depth the edge level is read on is the boundary layer's either way: the edges are fitted as before
    assert CR._stack_depth(first, 1.2, n, None) == pytest.approx(ask.fallback["bl_delta_m"], rel=1e-3)
    assert CR.feature_level_of(out) == 4


def test_typed_layers_get_no_spare():
    for typed in ("n_layers", "first_m"):
        ask = _ask("10 m/s", 0.06)
        setattr(ask, typed, 5 if typed == "n_layers" else 2e-5)
        assert CR._layers_typed(ask)
    ask = _ask("10 m/s", 0.06)
    assert not CR._layers_typed(ask)                               # the accepted proposal's y+ is ours
    ask.treatment_said = True
    assert CR._layers_typed(ask)                                   # a y+ the user said is theirs
    typed = _ask("10 m/s", 0.06)
    typed.n_layers = 5
    out = CR.snappy_dict(typed, SHM, wall_cell_m=WC, relative_ok=True, relative_now=False)
    assert int(_num(out, "nSurfaceLayers")) == 5 and "spare_cells" not in (typed.fallback or {})
