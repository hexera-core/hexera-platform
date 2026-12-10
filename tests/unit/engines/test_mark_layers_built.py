"""VER-mark10 built: a thinner first layer asked at a mark is built by the hex core wall stage - the marked columns
re-spaced under the same top and count, graded back round the mark, the rest of the wall exactly as planned - and
measured after the mesher against the plan's first layer there."""
from __future__ import annotations

import json

import numpy as np

from meshpipeline.engines import mark_rework as MRW
from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
from meshpipeline.engines.bodyfit import mark_sizing as MKS
from meshpipeline.engines.bodyfit import prism_layers as PL

H = np.array([0.0, 1.0, 2.2, 3.64, 5.368])          # 4 layers, first 1 mm, growth 1.2


def test_a_column_respaced_keeps_its_top_and_count_with_a_thinner_first_layer():
    got = PL.respaced(H[None, :], np.array([0.7]))[0]
    assert np.isclose(got[-1], H[-1]) and np.isclose(got[1], 0.7)
    dz = np.diff(got)
    assert np.all(dz > 0) and np.all(dz[1:] / dz[:-1] <= PL.MARK_GROWTH_MAX + 1e-9)
    # thinner than the steepest growth can carry to the top: the first layer as asked, the column ends lower
    thin = PL.respaced(H[None, :], np.array([0.25]))[0]
    assert np.isclose(thin[1], 0.25) and thin[-1] < H[-1] and np.all(np.diff(thin) > 0)
    assert np.allclose(np.diff(thin)[1:] / np.diff(thin)[:-1], PL.MARK_GROWTH_MAX)
    assert np.allclose(PL.respaced(H[None, :], np.array([1.0]))[0], H)


def test_a_lowered_column_keeps_its_levels_over_its_count_at_its_top():
    col = np.array([[0.0, 1.0, 2.2, 2.2, 2.2]])        # 2 layers, its levels over them at its top
    got = PL.respaced(col, np.array([0.9]))[0]
    assert np.isclose(got[1], 0.9) and np.allclose(got[2:], 2.2)


def _stack(first_at=None):
    g = np.mgrid[0:5, 0:5].reshape(2, -1).T.astype(float) * 10.0
    V = np.c_[g, np.zeros(len(g))]
    T = np.array([[i * 5 + j, i * 5 + j + 1, (i + 1) * 5 + j] for i in range(4) for j in range(4)])
    D = np.tile([0.0, 0.0, 1.0], (len(V), 1))
    return PL.LayerStack(V=V, T=T, D=D, s=np.ones(len(V)), H=H, layered=np.ones(len(T), bool), first_at=first_at)


def test_only_the_marked_columns_change_and_they_grade_back():
    plain = _stack()
    a = PL.first_scale_at(plain.V, [0.0, 0.0, 0.0], 10.0, 0.5, 10.0)
    assert a[0] == 0.5 and a[1] == 0.5 and np.isclose(a[2], 1.0) and a[-1] == 1.0       # 0, 10 mm: in; 20 mm: back
    st = _stack(a)
    hp, hb = plain.heights(np.arange(len(a))), st.heights(np.arange(len(a)))
    far = a >= 1.0
    assert np.array_equal(hp[far], hb[far]), "the rest of the wall exactly as planned"
    assert np.isclose(hb[0, 1], 0.5) and np.all(hb[:, -1] <= hp[:, -1] + 1e-12)
    mid = np.flatnonzero((a > 0.5) & (a < 1.0))
    assert len(mid) and np.all((hb[mid, 1] > 0.5) & (hb[mid, 1] < 1.0))                   # graded between


def test_the_wall_stage_plans_and_records_the_marks(tmp_path):
    (tmp_path / MRW.FILE).write_text(json.dumps([
        {"ordinal": 1, "center_m": [0.0, 0.0, 0.0], "radius_m": 0.01, "ask": {"kind": "layers", "first_factor": 0.5}},
        {"ordinal": 2, "center_m": [0.04, 0.04, 0.0], "radius_m": 0.01, "ask": {"kind": "layers", "first_mm": 2.0}},
        {"ordinal": 3, "center_m": [0.02, 0.02, 0.0], "radius_m": 0.01, "ask": {"kind": "finer", "factor": 0.5}}]))
    got = MKS.layer_marks(tmp_path, 0.001)
    assert [(m["ordinal"], m["factor"]) for m in got] == [(1, 0.5)]          # 2 mm is thicker than 1 mm; 3 is a size
    spec = {"layer_marks": got}
    a = BM.layer_marks_at(spec, _stack().V)
    st = _stack(a)
    BM.record_layer_marks(tmp_path, spec, st)
    row = json.loads((tmp_path / BM.LAYER_MARKS_FILE).read_text())[0]
    assert row["nodes"] > 0 and np.isclose(row["plan_first_mm"], 1.0) and row["built_first_mm"] < 0.8
    assert st.first_at is a, "the record leaves the stack as built"
    # after the mesher: the row reads the stage's record (no split on top of it)
    assert MRW._layer_built(tmp_path, {"ordinal": 1}, {"ws": str(tmp_path)})["ordinal"] == 1
    assert MRW._layer_built(tmp_path, {"ordinal": 2}, {"ws": str(tmp_path)}) is None
    assert BM.LAYER_MARKS_FILE == MRW.LAYER_MARKS_FILE


def test_the_first_layer_at_the_mark_is_measured_against_the_rest_of_the_wall_alike():
    # one wall: quads on z = 0, x 0..100 mm; a cell over each, 1 mm tall under the mark (x < 10), 2 mm beyond 20 mm,
    # and cut cubes 16 mm tall (no layer) in between and far out - left out of both
    xs = np.arange(0.0, 100.0, 2.0)
    hs = np.where(xs < 10, 1.0, np.where(xs > 20, 2.0, 16.0))
    hs[-5:] = 16.0
    Cf = np.c_[xs + 1.0, np.zeros(len(xs)), np.zeros(len(xs))] * 1e-3
    Sf = np.tile([0.0, 0.0, -1.0], (len(xs), 1))
    cc = Cf + np.c_[np.zeros((len(xs), 2)), hs / 2.0] * 1e-3
    m = {"owner": np.arange(len(xs))}
    import meshpipeline.engines.cfd_cell_measures as CM
    orig = CM._faces
    CM._faces = lambda _m: (Cf, Sf)
    try:
        at, rest = MRW._first_layer_at(m, cc, [{"start": 0, "n": len(xs)}], [0.0, 0.0, 0.0], 0.010, 0.005)
    finally:
        CM._faces = orig
    assert np.isclose(at, 1e-3) and np.isclose(rest, 2e-3)
