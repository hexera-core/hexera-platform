# Responsibility: Verify LAD-cfd-tmp36..tmp39 on the hex core's layers: a wrapped wall keeps the asked count at every spot (heights scaled to fit, none only where nothing fits, said with where), the cubes are cut on the local stack, the census counts the extrusion's own layer cells, and a thin stack is said as a problem.
# Boundaries: pure numpy (vtk for the gap rays, scipy for the nearest nodes); no mesher.
from __future__ import annotations

import json

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import hexcore as HX
from meshpipeline.engines.bodyfit import prism_layers as PL


def _grid(nx, ny, f):
    u, v = np.meshgrid(np.linspace(0, 1, nx), np.linspace(0, 1, ny), indexing="ij")
    V = np.array([f(a, b) for a, b in zip(u.ravel(), v.ravel(), strict=True)], dtype=float)
    T = []
    for i in range(nx - 1):
        for j in range(ny - 1):
            p, q, r, s = i * ny + j, (i + 1) * ny + j, (i + 1) * ny + j + 1, i * ny + j + 1
            T += [(p, q, r), (p, r, s)]
    return V, np.array(T)


def _graded_box(n=10, power=2.5):
    """A closed box 0..10 x 0..4 x 0..4 mm facing out, its cells far smaller near x = 0 than near x = 10."""
    lo, hi = np.zeros(3), np.array([10.0, 4.0, 4.0])
    faces = [
        (lambda a, b: [lo[0], lo[1] + a * hi[1], lo[2] + b * hi[2]], True),
        (lambda a, b: [hi[0], lo[1] + a * hi[1], lo[2] + b * hi[2]], False),
        (lambda a, b: [a * hi[0], lo[1], b * hi[2]], False),
        (lambda a, b: [a * hi[0], hi[1], b * hi[2]], True),
        (lambda a, b: [a * hi[0], b * hi[1], lo[2]], True),
        (lambda a, b: [a * hi[0], b * hi[1], hi[2]], False),
    ]
    Vs, Ts, off = [], [], 0
    for f, flip in faces:
        V, T = _grid(n, n, f)
        Vs.append(V)
        Ts.append((T[:, [0, 2, 1]] if flip else T) + off)
        off += len(V)
    key, inv = np.unique(np.round(np.vstack(Vs), 9), axis=0, return_inverse=True)
    V, T = key, inv.ravel()[np.vstack(Ts)]
    V[:, 0] = 10.0 * (V[:, 0] / 10.0) ** power
    return V, T


FIRST, GROWTH, N = 0.3, 1.2, 5


def _kept(V, T, **kw):
    plan = PL.local_plan_scale(V, T, first=FIRST, growth=GROWTH, n=N, mean_width=True)
    return PL.build(V, T, first=FIRST, growth=GROWTH, n=N, plan_scale=plan, keep_count=True, **kw)


def test_tmp36_every_spot_keeps_the_asked_count_its_heights_scaled_to_fit():
    V, T = _graded_box()
    st = _kept(V, T)
    assert st.record["keep_count_rule"] == PL.RULE_KEEP_COUNT == "LAD-cfd-tmp36"
    k = st.counts()
    assert set(k[st.s > 0].tolist()) == {N}                        # every column holds every asked layer
    fc = PL.first_cells(st, FIRST)
    assert fc["by_count"].get(N, 0.0) > 0.9                         # ...over nearly all the wall
    hz = st.heights(np.arange(len(V)))
    live = st.s > 0
    assert hz[live, 1].min() < 0.5 * FIRST                          # the first layer thinner where the cells are small
    top = hz[live, -1] - hz[live, -2]
    assert (top <= PL.FLAT_TOP * PL.node_width(V, T)[live] * (1 + 1e-9)).all()   # the top layer flat on its spot
    # the same wall counted the tmp25 way: one thin layer where the first asked layer is taller than the room
    st25 = PL.build(V, T, first=FIRST, growth=GROWTH, n=N, stepped=True,
                    plan_scale=PL.local_plan_scale(V, T, first=FIRST, growth=GROWTH, n=N, stepped=True))
    assert 1 in set(st25.counts()[st25.s > 0].tolist())


def test_tmp36_where_no_layer_fits_is_said_with_where_and_how_much():
    from meshpipeline.engines.bodyfit.wrapped_run import per_spot_words
    V, T = _graded_box()
    bare = (V[:, 0] > 9.0) & (V[:, 1] < 1.5)                        # a spot the caller takes the layers off
    st = _kept(V, T, bare_nodes=bare)
    fc = PL.first_cells(st, FIRST)
    bs = fc["bare_spots"]
    assert bs["count"] >= 1 and 0.0 < bs["area_share"] < 0.2
    at = np.array(bs["largest"][0]["at_mm"])
    assert at[0] > 8.0 and at[1] < 2.0                              # the largest bare spot is where it was made bare
    w = per_spot_words(fc)
    assert w.startswith(f"All {N} wall layers asked are built on ") and "has none, where no layer fits" in w
    assert "near (" in w and "fewer on the rest" not in w


def test_tmp37_the_cut_stands_on_the_local_stack():
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    nodes = np.array([[0.0, 0, 0], [1.0, 0, 0], [10.0, 0, 0]])
    tops = np.array([0.1, 0.5, 2.0])
    got = HX.local_stack(np.array([[0.2, 0.3, 0], [9.5, 0.2, 0]]), nodes, tops, k=2)
    assert got.tolist() == [0.5, 2.0]                               # the tallest of the nearest nodes' columns
    # a cube 1.2 from the wall: kept over a thin local stack, cut where the stack is the plan's
    cut = HX.cut_cells(np.array([1.2, 1.2]), np.array([0.2, 0.2]), np.array([0.05, 1.0]), 0.5)
    assert cut.tolist() == [False, True]
    V, T = _graded_box()
    spec = {"wrapped": True, "layers": N, "first_m": FIRST / 1000.0, "layer_growth": GROWTH}
    t = BM.planned_tops(V, T, spec)
    total = float(PL.stack_heights(FIRST, GROWTH, N)[-1])
    assert t.shape == (len(V),) and t.max() <= total + 1e-9
    side = (V[:, 0] > 1e-9) & (V[:, 0] < 10.0 - 1e-9)               # the long sides, graded along x
    assert t[side & (V[:, 0] < 0.2)].max() < 0.5 * t[side & (V[:, 0] > 6.0)].min()   # lower where the cells are small
    st = _kept(V, T)
    built = st.heights(np.arange(len(V)))[:, -1]
    assert (built <= t + 1e-9).all()                                # never under the real stack: the cut stays clear
    assert BM.planned_tops(V, T, {**spec, "wrapped": False}) is None


def _tall_plate(tmp_path):
    """Three prism layers 2, 2.4 and 2.88 mm tall on a flat wall of 1 mm cells (taller than their faces are wide),
    written as a polyMesh with the extrusion's record."""
    V, T = _grid(6, 6, lambda a, b: [5.0 * a, 5.0 * b, 0.0])
    D = np.tile([0.0, 0.0, 1.0], (len(V), 1))
    st = PL.LayerStack(V=V, T=T, D=D, s=np.ones(len(V)), H=PL.stack_heights(2.0, 1.2, 3), layered=np.ones(len(T), bool))
    C = st.step_cells()
    nv = len(V)
    pm = tmp_path / "pm"
    PL.write_polymesh(pm, st.points(), np.zeros((0, 4)), C["prisms"], st.split_sides(),
                      lambda rows: np.where((rows[:, :3] < nv).all(axis=1), 0, 1), ["body", "open"],
                      ["wall", "patch"], scale=1.0, cells=C)
    return pm


def test_tmp38_the_census_counts_the_extrusions_own_layer_cells(tmp_path):
    from meshpipeline.engines import layer_census as LC
    pm = _tall_plate(tmp_path)
    rec = json.loads((pm / LC.LAYER_CELLS_FILE).read_text())
    assert rec["first"] == 0 and rec["count"] > 0 and rec["samples"]
    per, why = LC.census(pm, 3, ["body"])
    assert not why and per["body"]["layer_count_basis"] == "extrusion"
    assert per["body"]["area_with_full_layers"] == pytest.approx(1.0)
    # the same mesh with no record: the shape tests read these tall cells as no layer (as before, for every engine)
    rec_text = (pm / LC.LAYER_CELLS_FILE).read_text()
    (pm / LC.LAYER_CELLS_FILE).unlink()
    per0, _ = LC.census(pm, 3, ["body"])
    assert per0["body"]["layer_count_basis"] == "shape" and per0["body"]["area_with_any_layer"] == 0.0
    # a record that does not fit this mesh (another mesh in the folder) is not used
    bad = json.loads(rec_text)
    bad["samples"] = {k: [x + 1.0 for x in v] for k, v in bad["samples"].items()}
    (pm / LC.LAYER_CELLS_FILE).write_text(json.dumps(bad))
    per1, _ = LC.census(pm, 3, ["body"])
    assert per1["body"]["layer_count_basis"] == "shape"


def test_tmp39_a_thin_stack_is_said_as_a_problem():
    from meshpipeline.engines import layer_census as LC
    from meshpipeline.engines.bodyfit import plan as P
    per = {"body": {"area_m2": 2.0, "layers_by_area": {0: 0.1, 1: 0.6, 3: 0.3}, "layer_count_basis": "extrusion"}}
    b = LC.built_layers(per, 3)
    assert b["median_built"] == 1 and b["half_of_asked"] == 2 and b["half_area_pct"] == pytest.approx(30.0)
    assert b["full_area_pct"] == pytest.approx(30.0) and b["basis"] == "extrusion"
    w = P.thin_layers_words(b)
    assert w.startswith("Problem to fix:") and "3 layers were asked" in w and "30% of the wall has at least 2" in w
    good = LC.built_layers({"body": {"area_m2": 1.0, "layers_by_area": {3: 0.7, 1: 0.3}}}, 3)
    assert good["median_built"] == 3 and P.thin_layers_words(good) == ""
    assert P.RULE_THIN == "LAD-cfd-tmp39" and P.thin_layers_words({}) == ""
