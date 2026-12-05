# Responsibility: Verify LAD-cfd-tmp42..tmp44 on the hex core's layers and band: a lowered column is re-spaced (first height kept, last layer aimed at its face's width; a typed count kept, a planned one free and stepped one layer at a time), the cubes' cut stands on the room's stack (never under the built one, the gap rays cast once), and the band is counted from the layer top.
# Boundaries: pure numpy (vtk for the gap rays, scipy for the nearest points); no mesher.
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
from meshpipeline.engines.bodyfit import hexcore as HX
from meshpipeline.engines.bodyfit import hexcore_block as HB
from meshpipeline.engines.bodyfit import prism_layers as PL
from meshpipeline.engines.bodyfit import wrapped_run as WR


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


FIRST, GROWTH, N = 0.5, 1.2, 10
CHAIN = np.array([1.0, 0.8, 0.6, 0.45, 0.35, 0.3])
EDGES = np.array([[i, i + 1] for i in range(len(CHAIN) - 1)])


def _profile(typed, width=5.0):
    H = PL.stack_heights(FIRST, GROWTH, N)
    return H, PL.TopProfile(H, np.full(len(CHAIN), width), EDGES, typed)


def test_tmp42_a_plan_count_column_is_respaced_first_kept_top_near_its_face():
    H, tp = _profile(False)
    h = tp.heights(CHAIN, np.arange(len(CHAIN)))
    k = tp.counts(CHAIN)
    assert PL.RULE_TOP_PROFILE == "LAD-cfd-tmp42"
    # the column the room does not lower keeps the planned stack exactly
    np.testing.assert_array_equal(h[0], H)
    room = CHAIN * H[-1]
    aim = PL.TOP_REL * 5.0
    for i in range(1, len(CHAIN)):
        layers = np.diff(h[i])[: k[i]]
        assert layers[0] == pytest.approx(FIRST)                 # the first height kept
        assert h[i, -1] <= room[i] * (1 + 1e-9)                   # never taller than the room
        g = layers[1:] / layers[:-1]
        assert np.all(g >= PL.TOP_GROWTH[0] - 1e-9) and np.all(g <= PL.TOP_GROWTH[1] + 1e-9)
        squashed = CHAIN[i] * (H[-1] - H[-2])                     # the old top: every height scaled down
        assert layers[-1] >= squashed                             # the top of a lowered column is not squashed
        assert layers[-1] <= max(aim, H[-1] - H[-2]) * (1 + 1e-9)
    # deep down, the top is much nearer its aim than the squashed one
    d = np.diff(h[-1])[: k[-1]]
    assert d[-1] / aim > 1.3 * CHAIN[-1] * (H[-1] - H[-2]) / aim
    # counts step one layer at a time between neighbours, and the plan's stack is not lowered to make the steps
    assert np.all(np.abs(np.diff(k)) <= PL.STEP_GRADE)
    assert k[0] == N and (k[1:] < N).all()


def test_tmp42_a_pass_that_changes_a_few_scales_gives_what_a_fresh_solve_gives():
    rng = np.random.default_rng(3)
    H = PL.stack_heights(FIRST, GROWTH, N)
    nv = 400
    E = np.column_stack([np.arange(nv - 1), np.arange(1, nv)])
    w = rng.uniform(0.5, 6.0, nv)
    s = np.clip(rng.uniform(0.2, 1.4, nv), 0.0, 1.0)
    for typed in (False, True):
        kept = PL.TopProfile(H, w, E, typed)
        kept.heights(s, np.arange(nv))
        s2 = s.copy()
        s2[::7] *= 0.6
        a = kept.heights(s2, np.arange(nv))
        b = PL.TopProfile(H, w, E, typed).heights(s2, np.arange(nv))
        np.testing.assert_array_equal(a, b)


def test_tmp42_a_typed_count_is_kept_and_a_thin_top_is_marked():
    H, tp = _profile(True)
    k = tp.counts(CHAIN)
    assert (k == N).all()                                       # the user's count, every column
    h = tp.heights(CHAIN, np.arange(len(CHAIN)))
    room = CHAIN * H[-1]
    for i in range(1, len(CHAIN)):
        assert h[i, -1] <= room[i] * (1 + 1e-9)
        d = np.diff(h[i])
        if room[i] >= N * FIRST:
            assert d[0] == pytest.approx(FIRST)                  # room for the first: kept, only the growth re-grown
            assert d[-1] <= PL.TOP_REL * 5.0 * (1 + 1e-6)
        else:
            np.testing.assert_allclose(d, room[i] / N)          # too little room even for that: even layers
    # where the room cannot give the top its aim the place is marked to be said
    assert tp.thin[1:].any()
    assert not tp.thin[0]


def test_tmp42_a_wide_face_keeps_the_typed_top_at_the_aim_not_over_it():
    # a column lowered on faces narrow for its stack: the growth comes down until the top is the aim, the stack lower
    H = PL.stack_heights(FIRST, GROWTH, N)
    tp = PL.TopProfile(H, np.full(2, 2.0), np.array([[0, 1]]), True)
    h = tp.heights(np.array([0.95, 0.9]), np.arange(2))
    d = np.diff(h[1])
    assert d[-1] == pytest.approx(PL.TOP_REL * 2.0, rel=1e-3)
    assert d[0] == pytest.approx(FIRST)


def test_tmp42_build_respaces_the_lowered_columns_and_says_so():
    V, T = _graded_box()
    for typed in (False, True):
        st = PL.build(V, T, first=0.3, growth=1.2, n=5, keep_count=True, room_cap=True,
                      top_profile={"typed": typed})
        assert st.profile is not None and st.varied
        rec = st.record["top_profile"]
        assert rec["rule"] == "LAD-cfd-tmp42" and rec["count_typed"] is typed
        assert 0.0 <= rec["columns_respaced_share"] <= 1.0
        tops = st.heights(np.arange(len(V)))[:, -1]
        assert np.all(tops <= st.s * st.H[-1] + 1e-9)            # the room's height is never passed
        k = st.counts()
        if typed:
            assert (k[st.s > 0] == 5).all()
            assert "thin_top" in rec
        else:
            E = PL._edges(T)
            both = (k[E[:, 0]] > 0) & (k[E[:, 1]] > 0)
            assert np.all(np.abs(k[E[both, 0]] - k[E[both, 1]]) <= PL.STEP_GRADE)
            assert "fewer" in rec
        cells = st.step_cells()                                  # the stitch's cells are made on the re-spaced stack
        assert len(cells["cell_of"]) == len(st.prisms())
        fc = PL.first_cells(st, 0.3)
        assert fc["top_profile"] is rec


def _closed_cells(st, tmp_path):
    from collections import Counter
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
    edges = [Counter() for _ in range(ncell)]
    nfaces = np.zeros(ncell, int)
    for i, f in enumerate(faces):
        a = sum(np.cross(P[f[k]], P[f[(k + 1) % len(f)]]) for k in range(len(f))) / 2
        for c, sg in [(own[i], 1.0)] + ([(nei[i], -1.0)] if i < len(nei) else []):
            area[c] += sg * a
            nfaces[c] += 1
            for k in range(len(f)):
                edges[c][tuple(sorted((f[k], f[(k + 1) % len(f)])))] += 1
    return out, area, edges, nfaces


def test_tmp42_a_respaced_stack_gives_closed_cells_and_no_empty_ones(tmp_path):
    V, T = _graded_box()
    st = PL.build(V, T, first=0.05, growth=1.2, n=6, keep_count=True, room_cap=True, top_profile={"typed": False})
    k = st.counts()
    assert len(set(k[k > 0].tolist())) > 1                       # several counts on one wall
    out, area, edges, nfaces = _closed_cells(st, tmp_path)
    assert out["faces_shared_by_3_or_more"] == 0
    assert (nfaces >= 4).all()
    assert np.abs(area).max() < 1e-9 and all(set(e.values()) == {2} for e in edges)


def test_tmp42_off_builds_as_before():
    V, T = _graded_box()
    a = PL.build(V, T, first=0.3, growth=1.2, n=5, keep_count=True, room_cap=True)
    assert a.profile is None and "top_profile" not in a.record


def test_lay_tmp1_the_full_stack_is_said_against_the_count_asked():
    V, T = _graded_box()
    full = PL.build(V, T, first=0.05, growth=1.2, n=4)
    short = PL.build(V, T, first=0.05, growth=1.2, n=4, asked=6)
    r, s = full.record, short.record
    # the count asked is built: one share, the same both ways
    assert r["stack_layers_asked"] == r["stack_layers_built"] == 4
    assert r["wall_full_stack_share"] == r["wall_full_built_share"] > 0.5
    # four built of six asked: no full stack against the asked count; the share with every built layer said apart
    assert (s["stack_layers_asked"], s["stack_layers_built"]) == (6, 4)
    assert s["wall_full_stack_share"] == 0.0
    assert s["wall_full_built_share"] == r["wall_full_built_share"]
    assert s["full_stack_rule"] == PL.RULE_FULL_ASKED
    # an asked count under the built one never lowers it
    assert PL.build(V, T, first=0.05, growth=1.2, n=4, asked=2).record["stack_layers_asked"] == 4


def test_lay_tmp1_the_census_full_stack_is_the_asked_count():
    from meshpipeline.engines import layer_census as LC
    per = {"body": {"area_m2": 1.0, "layers_by_area": {0: 0.2, 6: 0.3, 12: 0.5}, "layer_count_basis": "extrusion"}}
    b = LC.built_layers(per, 12, asked=15)
    # 12 aimed of 15 asked: no full stack; the aimed stack on half the wall said apart; half of 15 is 8
    assert b["full_area_pct"] == 0.0 and b["full_aimed_area_pct"] == pytest.approx(50.0)
    assert b["half_of_asked"] == 8 and b["half_area_pct"] == pytest.approx(50.0)
    same = LC.built_layers(per, 12)
    assert same["full_area_pct"] == same["full_aimed_area_pct"] == pytest.approx(50.0)


def test_tmp42_the_switch_and_the_typed_record(monkeypatch):
    spec = {"layers": 5, "wrapped": True, "layers_typed": True}
    monkeypatch.setattr(BM, "TOP_PROFILE_ON", False)
    assert BM.top_profile_of(spec) is None
    monkeypatch.setattr(BM, "TOP_PROFILE_ON", True)
    assert BM.top_profile_of(spec) == {"typed": True}
    assert BM.top_profile_of({"layers": 5}) == {"typed": False}
    assert BM.top_profile_of({"layers": 1}) is None


def test_tmp42_the_words_say_where_and_how_many_in_plain_words():
    spot = {"count": 3, "area_share": 0.12, "largest": [{"at_mm": [1.0, 2.0, 3.0], "area_share": 0.05}]}
    free = WR.top_profile_words({"count_typed": False, "fewer": spot, "fewer_by_count": {"3": 0.08, "4": 0.04}}, 5)
    assert "12% of the wall" in free and "3 on 8%" in free and "(1, 2, 3) mm" in free and "3 spots" in free
    typed = WR.top_profile_words({"count_typed": True, "thin_top": spot}, 5)
    assert "you asked for are kept" in typed and "12% of the wall" in typed
    assert WR.top_profile_words({"count_typed": True, "thin_top": {"area_share": 0.001}}, 5) == ""
    for w in (free, typed):
        for word in ("snappy", "cfMesh", "gmsh", "Netgen", "HXT", "OpenCASCADE", "LAD-", "tmp"):
            assert word not in w
    fc = {"layers_asked": 5, "by_count": {"5": 1.0}, "keep_count_rule": "LAD-cfd-tmp36",
          "top_profile": {"count_typed": True, "thin_top": spot}}
    assert "top layer stays thin" in WR.per_spot_words(fc)


def test_tmp43_the_room_tops_never_fall_under_the_built_stack_and_the_rays_are_cast_once(tmp_path, monkeypatch):
    V, T = _graded_box()
    cache = tmp_path / "gaps.npz"
    tops = PL.room_tops(V, T, first=0.3, growth=1.2, n=5, gap_cache=cache)
    assert PL.RULE_ROOM_TOPS == "LAD-cfd-tmp43"
    assert cache.is_file()

    def no_rays(*_a, **_k):
        raise AssertionError("the gap rays were cast again")
    monkeypatch.setattr(PL, "_gap_limits", no_rays)
    for kw in ({}, {"top_profile": {"typed": False}}):
        st = PL.build(V, T, first=0.3, growth=1.2, n=5, keep_count=True, room_cap=True, gap_cache=cache, **kw)
        built = st.heights(np.arange(len(V)))[:, -1] * (st.s > 0)
        assert np.all(built <= tops + 1e-9)
    # a cache for another wall is not read
    V2 = V * 1.01
    with pytest.raises(AssertionError):
        PL.room_tops(V2, T, first=0.3, growth=1.2, n=5, gap_cache=cache)


def test_tmp44_the_counted_band_is_about_two_cube_edges():
    e = 1.0
    h0 = 0.5 * e
    reach = float(HX.band_reach(h0, e))
    assert HX.RULE_BAND_COUNTED == "LAD-cfd-tmp44"
    assert reach == pytest.approx((e - h0) / (HX.BAND_RATIO - 1.0))
    # the nearest face of a kept cube is at least the top + the counted cells + one cube edge
    top = 2.0
    face = top + reach + HX.BAND_MARGIN_EDGES * e
    centre_kept = face + 0.5 * e + 1e-6           # a cube whose face parallel to the wall is at `face`
    assert not HX.cut_counted(np.array([centre_kept]), np.array([e]), np.array([top]), np.array([h0]))[0]
    assert HX.cut_counted(np.array([centre_kept - 0.01]), np.array([e]), np.array([top]), np.array([h0]))[0]
    assert 1.5 <= (face - top) / e <= 2.5
    # a top already the cube's size: one edge of band
    assert float(HX.band_reach(e, e)) == 0.0
    # the cubes worth weighing reach past every counted cut over a lower stack
    d = np.linspace(0, 10, 200)
    cut = HX.cut_counted(d, np.full_like(d, e), np.full_like(d, top), np.zeros_like(d))
    assert d[cut].max() < HX.counted_reach_max(top, e)


def test_tmp44_the_band_starts_from_the_tops_own_size_never_over_the_plans():
    V, T = _graded_box()
    tris = V[T] / 1000.0
    spec = {"wall_m": 0.002, "layers": 0}
    pts = np.array([[0.0005, -0.0002, 0.002], [0.0095, -0.0002, 0.002]])     # over a side, fine end and coarse end
    h0 = HB.band_top_size(pts, tris, spec)
    assert h0[0] < h0[1]                          # finer over the finer wall
    assert np.all(h0 <= HX.top_size(0.002) + 1e-15)
