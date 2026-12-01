# Responsibility: Verify CFDREQ-53: each thin face is sized on its own thickness (a region's thin tail is a region of its own) and the thin plan says its cells across the way the CAD check reads them (VER-22's thinnest 5%, one shared definition).
# Boundaries: engines/thin_body.py on synthetic metre triangles, and the reading cad_fidelity shares; no mesher runs.
from __future__ import annotations

import json

import numpy as np
import pytest
from tests.unit.engines.test_thin_body import _grid, _wedge

from meshpipeline.engines import thin_body as TB


def _blunt(root=0.02, tail=0.006, chord=0.3, span=1.0, nx=30, ny=10):
    """A wing whose trailing edge is cut blunt: 20 mm at the root down to 6 mm at the edge."""
    top = _grid(0, chord, 0, span, lambda x, _y: root + (tail - root) * x / chord, nx, ny)
    bot = _grid(0, chord, 0, span, lambda _x, _y: 0.0, nx, ny, flip=True)
    le = [[[0, 0, 0], [0, 0, root], [0, span, root]], [[0, 0, 0], [0, span, root], [0, span, 0]]]
    te = [[[chord, 0, 0], [chord, span, tail], [chord, 0, tail]], [[chord, 0, 0], [chord, span, 0], [chord, span, tail]]]
    caps = [[[0, 0, 0], [chord, 0, 0], [0, 0, root]], [[chord, 0, 0], [chord, 0, tail], [0, 0, root]],
            [[0, span, 0], [0, span, root], [chord, span, 0]], [[chord, span, 0], [0, span, root], [chord, span, tail]]]
    return np.asarray(top + bot + le + te + caps, dtype=float)


def _old_check(t5, w, cell):
    """VER-22's reading as cad_fidelity._against_body computed it before it was shared (rulebook 139)."""
    o = np.argsort(t5)
    w5 = w[o]
    cum = np.cumsum(w5) / max(float(w5.sum()), 1e-300)
    v = float(t5[o][min(int(np.searchsorted(cum, 0.05)), len(o) - 1)])
    sel = o[: max(1, int(np.searchsorted(cum, 0.05)) + 1)]
    sel = sel[np.isfinite(t5[sel]) & (w[sel] > 0)]
    across = t5[sel] / np.maximum(cell[sel], 1e-300)
    ws = w[sel]
    oo = np.argsort(across)
    cw = np.cumsum(ws[oo]) / max(float(ws.sum()), 1e-300)
    mid = int(oo[min(int(np.searchsorted(cw, 0.5)), len(oo) - 1)])
    oo_t = np.argsort(t5[sel])
    cw_t = np.cumsum(ws[oo_t]) / max(float(ws.sum()), 1e-300)
    return v, float(t5[sel][oo_t[min(int(np.searchsorted(cw_t, 0.5)), len(oo_t) - 1)]]), float(across[mid]), \
        float(cell[sel][mid])


def test_the_shared_reading_is_the_check_s_reading_unchanged():
    rng = np.random.default_rng(7)
    t = rng.uniform(1e-4, 0.02, 5000)
    t[rng.random(5000) < 0.3] = np.inf            # points with no thickness count in the area
    w = rng.uniform(0.1, 2.0, 5000)
    cell = rng.uniform(5e-4, 4e-3, 5000)
    v, thin5, across, c = _old_check(t, w, cell)
    r = TB.thin5_reading(t, w, cell)
    assert r == {"cad_thin5_m": v, "thin5_m": thin5, "cells_across": across, "cell_m": c}
    assert TB.thin5_reading(t, w) == {"cad_thin5_m": v}


def test_the_check_reads_through_the_shared_reading():
    import inspect

    from meshpipeline.engines import cad_fidelity as CF
    assert "thin5_reading" in inspect.getsource(CF._against_body)


def test_a_wedge_s_thin_tail_gets_its_own_finer_level():
    # a wing closing to a knife edge: 20 mm at the root, nothing at the trailing edge, 36 mm wall cells
    p = TB.plan(_wedge(), wall_cell=0.036, budget_cells=1e12)
    assert p is not None and not p.held
    # one cluster is split by level: the trailing-edge strip is finer than the thick part of the same wing
    assert len({r.bump for r in p.kept}) >= 3
    cells = p.face_cells()
    thin = np.isfinite(p.thick) & (p.thick < TB.CELLS_ACROSS * p.wall_cell)
    reachable = thin & (p.thick >= TB.CELLS_ACROSS * p.wall_cell / 2.0 ** TB.MAX_LEVEL_BUMP)
    # every face the cap lets reach the rule gets it - none is left under 2 by the region it sits in
    assert (p.thick[reachable] / cells[reachable] >= TB.CELLS_ACROSS - 1e-9).all()
    # a knife edge never goes past the cap
    assert all(1 <= r.bump <= TB.MAX_LEVEL_BUMP for r in p.regions)


def test_the_plan_says_the_check_s_reading_at_its_own_cells():
    p = TB.plan(_wedge(), wall_cell=0.036, budget_cells=1e12)
    r = TB.thin5_reading(p.thick, p.area, p.face_cells())
    assert p.across_at_thinnest() == pytest.approx(r["cells_across"])
    assert p.thinnest_m() == pytest.approx(r["thin5_m"])
    rec = p.record()
    assert rec["across_at_thinnest"] == round(r["cells_across"], 2) and rec["reading_rule"] == TB.RULE_READING
    assert rec["thinnest_mm"] == round(r["thin5_m"] * 1e3, 4)
    # a knife edge at 36 mm wall cells: its thinnest 5% is thinner than the cap's cells can hold 2 across - said as it
    # is, never as the thicker region's 2+
    assert p.across_at_thinnest() < TB.CELLS_ACROSS
    assert "about 0.2 cells across the thinnest" in p.note()


def test_one_level_on_a_region_s_25th_percentile_would_leave_its_tail_short():
    # a blunt wing (20 -> 6 mm) at 36 mm wall cells: every face can reach 2 across within the cap. The old rule (one
    # level for the wing, on its 25th percentile) left its thinnest 5% under 2; each face at its own level does not
    p = TB.plan(_blunt(), wall_cell=0.036, budget_cells=1e12)
    assert p is not None and not p.held
    one = np.zeros(len(p.thick), dtype=int)
    ids = np.concatenate([r.ids for r in p.regions])
    tt, aa = p.thick[ids], p.area[ids]
    o = np.argsort(tt)
    cum = np.cumsum(aa[o])
    tk = float(tt[o][int(np.searchsorted(cum, 0.25 * cum[-1]))])
    one[ids] = int(np.ceil(np.log2(0.036 * TB.CELLS_ACROSS / tk) - 1e-9))
    old = TB.thin5_reading(p.thick, p.area, 0.036 / 2.0 ** one)
    assert old["cells_across"] < TB.CELLS_ACROSS <= p.across_at_thinnest()


# #
# the real seam: the plan the dict-writer leaves -> the built mesh's measure -> the record and the words
# #

def _cad_surface(T):
    from meshpipeline.engines import cad_fidelity as F
    pts = np.asarray(T, dtype=float).reshape(-1, 3)
    return F.Surface(pts, np.arange(len(pts)).reshape(-1, 3), np.zeros(len(T)))


def _check_on(T, cells):
    """The CAD check's body record on a mesh whose wall cell at each CAD face is `cells` (snappyHexMesh built every level
    it was given where the part is thin: the lab of 1 Dec, 0% of the thinnest 5% under its planned level)."""
    from meshpipeline.engines import cad_fidelity as F
    cad = _cad_surface(T)
    n = cad.n
    return F._against_body(cad, float(np.linalg.norm(np.ptp(cad.points, axis=0))), m2c=(None, None, None, None),
                           c2m=(np.zeros(n), cad.areas(), np.arange(n), cad.centroids()), wall_cell=0.036,
                           c2m_cell=np.asarray(cells, dtype=float))


def test_what_the_plan_records_is_what_the_check_reads_on_the_mesh_built_to_it(tmp_path):
    from meshpipeline.application.final_result import RunOutcome, mesh_size_record
    from meshpipeline.engines import cad_fidelity as F
    T = _blunt()
    p = TB.plan(T, wall_cell=0.036, budget_cells=1e12)
    ws = tmp_path / "ws"
    ws.mkdir()
    # what snappy_runner leaves: the record, the level surfaces and their distance refinements
    p.write(ws, engine="snappy", wall_level=3, base_cells=1_000_000, limit=20_000_000, full_rule=False)
    geom, refine = TB.snappy_regions(p, wall_level=3, max_level=10, base_cell=0.036 * 8,
                                     tri_dir=ws / "constant" / "triSurface" / "refine")
    assert "thin_level4" in geom and "mode distance" in refine
    rec_plan = json.loads((ws / TB.FILE).read_text())
    body = _check_on(T, p.face_cells())
    assert body["thin5_cells_across"] == pytest.approx(rec_plan["across_at_thinnest"], abs=0.01)
    assert body["thin5_m"] * 1e3 == pytest.approx(rec_plan["thinnest_mm"], rel=1e-3)
    assert rec_plan["across_at_thinnest"] >= F.THIN_CELLS_ACROSS_MIN
    # the report: no thin-part line from the check, and the delivered record carries the plan's same figure
    assert "cells across" not in F.body_words(body)
    size = mesh_size_record(RunOutcome(executor_success=True, quality={"cells": 2_000_000}), str(ws))
    assert size["thin_plan"]["across_at_thinnest"] == rec_plan["across_at_thinnest"]


def test_under_the_old_rule_the_plan_said_two_while_the_check_said_a_concern():
    # one level for the wing on its 25th percentile, its cells built as planned: the check reads under 2 and says so,
    # while the old plan's own figure (the thinnest region over its cell) read 2 or more - the disagreement fixed
    from meshpipeline.engines import cad_fidelity as F
    T = _blunt()
    p = TB.plan(T, wall_cell=0.036, budget_cells=1e12)
    ids = np.concatenate([r.ids for r in p.regions])
    tt, aa = p.thick[ids], p.area[ids]
    o = np.argsort(tt)
    tk = float(tt[o][int(np.searchsorted(np.cumsum(aa[o]), 0.25 * aa.sum()))])
    lvl = int(np.ceil(np.log2(0.036 * TB.CELLS_ACROSS / tk) - 1e-9))
    old_cells = np.full(len(T), 0.036)
    old_cells[ids] = 0.036 / 2.0 ** lvl
    assert tk / (0.036 / 2.0 ** lvl) >= TB.CELLS_ACROSS
    body = _check_on(T, old_cells)
    assert body["thin5_cells_across"] < F.THIN_CELLS_ACROSS_MIN
    assert "the mesh cannot follow them closely" in F.body_words(body)
