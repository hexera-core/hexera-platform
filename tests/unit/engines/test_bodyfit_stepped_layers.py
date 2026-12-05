# Responsibility: Verify LAD-cfd-tmp25, wrapped-wall layers counted per spot: each column holds the whole asked layers its wall cells hold at their asked heights, counts step one layer at a time, the cells close, and the words tell the coverage.
# Boundaries: pure numpy (vtk for the gap rays); no mesher.
from __future__ import annotations

from collections import Counter

import numpy as np
import pytest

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


def _closed_cells(st, tmp_path):
    nv = len(st.V)
    C = st.step_cells()
    out = PL.write_polymesh(tmp_path / "pm", st.points(), np.zeros((0, 4)), C["prisms"], st.split_sides(),
                            lambda rows: np.where((rows[:, :3] < nv).all(axis=1), 0, 1), ["body", "open"],
                            ["wall", "patch"], scale=1.0, cells=C)
    d = tmp_path / "pm"

    def body(name):
        txt = (d / name).read_text()
        return txt[txt.index("\n(\n") + 3: txt.rindex("\n)")].split("\n")
    P = np.array([[float(x) for x in r.strip("()").split()] for r in body("points")])
    faces = [[int(x) for x in r[r.index("(") + 1: -1].split()] for r in body("faces")]
    own = np.array([int(r) for r in body("owner")])
    nei = np.array([int(r) for r in body("neighbour")])
    ncell = int(out["cells"])
    area = np.zeros((ncell, 3))
    edges: list[Counter] = [Counter() for _ in range(ncell)]
    nfaces = np.zeros(ncell, int)
    used = np.zeros(len(P), bool)
    for i, f in enumerate(faces):
        used[f] = True
        a = sum(np.cross(P[f[k]], P[f[(k + 1) % len(f)]]) for k in range(len(f))) / 2
        for c, sg in [(own[i], 1.0)] + ([(nei[i], -1.0)] if i < len(nei) else []):
            area[c] += sg * a
            nfaces[c] += 1
            for k in range(len(f)):
                edges[c][tuple(sorted((f[k], f[(k + 1) % len(f)])))] += 1
    return out, area, edges, nfaces, used


def test_the_count_is_the_whole_layers_under_the_scale():
    H = PL.stack_heights(1.0, 1.2, 7)
    s = np.array([0.0, 0.03, H[1] / H[-1], 0.5, H[5] / H[-1], 0.999, 1.0])
    assert PL.stepped_count(H, s).tolist() == [0, 1, 1, 4, 5, 6, 7]
    h = PL.stepped_heights(H, s)
    assert np.allclose(h[1], [0] + [0.03 * H[-1]] * 7)          # under one asked layer: one thinner layer
    assert np.allclose(h[3][:5], H[:5]) and np.allclose(h[3][5:], H[4])   # 4 asked layers, the rest at the top
    assert np.allclose(h[6], H)


def test_the_flat_top_bound_counts_whole_layers():
    H = PL.stack_heights(1.0, 1.2, 7)
    s = PL.scale_for_top(H, np.array([0.5, 1.0, 1.25, 2.1, 10.0]), stepped=True)
    assert PL.stepped_count(H, s).tolist() == [1, 1, 2, 5, 7]
    assert s[0] == pytest.approx(0.5 / H[-1])                    # one layer 0.5 tall where not even one fits


def test_counts_step_one_layer_at_a_time_and_keep_the_asked_first_cell():
    V, T = _graded_box()
    first, n = 0.05, 6
    st = PL.build(V, T, first=first, growth=1.2, n=n, stepped=True,
                  plan_scale=PL.local_plan_scale(V, T, first=first, growth=1.2, n=n, stepped=True))
    k = st.counts()
    E = PL._edges(T)
    live = (k[E[:, 0]] > 0) & (k[E[:, 1]] > 0)
    assert np.abs(k[E[live, 0]] - k[E[live, 1]]).max() <= PL.STEP_GRADE
    assert k.max() == n and 1 in set(k.tolist())                 # the full stack on the big cells, one on the small
    hz = st.heights(np.arange(len(V)))
    whole = (k >= 1) & (st.s * st.H[-1] >= st.H[1] - 1e-12)
    assert np.allclose(hz[whole, 1], first)                      # the first cell as asked wherever a layer fits
    fc = PL.first_cells(st, first)
    assert fc["layers_asked"] == n and abs(sum(fc["by_count"].values()) - 1.0) < 1e-3
    assert fc["by_count"][n] > 0.3


def test_a_stepped_stack_gives_closed_cells_and_no_empty_ones(tmp_path):
    V, T = _graded_box()
    st = PL.build(V, T, first=0.05, growth=1.2, n=6, stepped=True)
    assert len(set(st.counts()[st.counts() > 0].tolist())) > 2    # several counts on one wall
    out, area, edges, nfaces, used = _closed_cells(st, tmp_path)
    assert out["faces_shared_by_3_or_more"] == 0
    assert (nfaces >= 4).all()                                    # every cell has faces (none left empty)
    assert np.abs(area).max() < 1e-9 and all(set(e.values()) == {2} for e in edges)
    assert used.all()                                             # every point is in a face
    assert out["prisms"] == int(st.prism_live().sum()) < st.n * int(st.layered.sum())


def test_the_old_rule_scales_every_height():
    V, T = _graded_box()
    st = PL.build(V, T, first=0.05, growth=1.2, n=6)
    assert not st.stepped and (st.counts()[st.s > 0] == 6).all()


def test_the_words_tell_the_coverage_spot_by_spot():
    from meshpipeline.engines.bodyfit.wrapped_run import first_cell_words, per_spot_words
    fc = {"asked_mm": 1.2, "area_at_ask_share": 0.9, "area_half_ask_share": 0.95, "layers_asked": 7,
          "by_count": {"7": 0.62, "6": 0.08, "3": 0.05, "1": 0.25}}
    w = per_spot_words(fc)
    assert w.startswith("7 wall layers were asked: all 7 are built on 62% of the wall, fewer on the rest, where the "
                        "wall cells are small (6 on 8%, 1 on 25%)")
    assert "hold 1" not in first_cell_words(fc, {"asked": 7, "per_spot": True})
    assert per_spot_words({**fc, "by_count": {"7": 1.0}}).startswith("All 7 wall layers asked are built")
    assert per_spot_words({"asked_mm": 1.0}) == ""
