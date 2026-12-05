# Responsibility: Verify that route P's memory and speed work changed no answer: the self-crossing check in blocks finds the same triangles as every pair judged at once (spheres through each other, near-parallel sheets, boxes), any block size gives the same pairs, the stitch's plain faces and tables match the earlier straightforward ones, and the polyMesh text is the same characters; the level-face check kept between passes flags and builds what measuring every face does.
# Boundaries: pure numpy on small synthetic walls; no mesher.
from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest
from tests.unit.engines.test_bodyfit_prism_layers import _box, _grid

from meshpipeline.engines.bodyfit import prism_layers as PL


def _cat(*parts):
    Vs, Ts, o = [], [], 0
    for V, T in parts:
        Vs.append(V)
        Ts.append(np.asarray(T) + o)
        o += len(V)
    return np.vstack(Vs), np.vstack(Ts).astype(np.int64)


def _sphere(c, r, n):
    return _grid(n, n, lambda a, b: [c[0] + r * np.sin(np.pi * a) * np.cos(2 * np.pi * b),
                                     c[1] + r * np.sin(np.pi * a) * np.sin(2 * np.pi * b), c[2] + r * np.cos(np.pi * a)])


def _sheets(gap, wobble):
    """Two slanted sheets `gap` apart (plus a wobble that may take the upper one through the lower), meshed apart."""
    def lower(a, b):
        return [10 * a, 10 * b, 3 * a + 2 * b]

    def upper(a, b):
        return [10 * a, 10 * b, 3 * a + 2 * b + gap + wobble * np.sin(9 * a)]
    return _cat(_grid(25, 23, lower), _grid(23, 27, upper))


def _all_pairs_crossing(P, F):
    """The answer with every pair of triangles judged at once (the earlier check's test on all pairs)."""
    i, j = np.triu_indices(len(F), 1)
    share = (F[i][:, :, None] == F[j][:, None, :]).any(axis=(1, 2))
    a, b = i[~share], j[~share]
    hit = np.zeros(len(a), bool)
    for x, y in ((a, b), (b, a)):
        T0 = P[F[y]]
        for e0, e1 in ((0, 1), (1, 2), (2, 0)):
            hit |= PL._seg_hits_tri(P[F[x][:, e0]], P[F[x][:, e1]], T0[:, 0], T0[:, 1], T0[:, 2])
    return np.unique(np.concatenate([a[hit], b[hit]]))


CASES = {
    "spheres through each other": lambda: _cat(_sphere([0, 0, 0], 1.0, 22), _sphere([1.2, 0.3, 0.1], 0.8, 18)),
    "parallel sheets apart": lambda: _sheets(0.05, 0.0),
    "parallel sheets crossing": lambda: _sheets(0.02, 0.03),
    "boxes through each other": lambda: _cat(_box([0, 0, 0], [2, 2, 2], 6), _box([1, 1, 1], [3, 3, 1.5], 5),
                                             _box([0.5, 0.5, -1], [1.5, 1.5, 4], 4)),
}


@pytest.mark.parametrize("name", list(CASES))
def test_the_crossing_check_in_blocks_finds_what_every_pair_at_once_finds(name, monkeypatch):
    P, F = CASES[name]()
    want = _all_pairs_crossing(P, F)
    assert np.array_equal(PL.crossing_triangles(P, F), want)
    if name == "parallel sheets crossing":
        assert len(want) > 0
    if name == "parallel sheets apart":
        assert len(want) == 0
    # tiny blocks: the same answer, the memory bounded by the block whatever the count of close pairs
    real = PL._box_pairs
    monkeypatch.setattr(PL, "_box_pairs", lambda lo, hi, block=0: real(lo, hi, 97))
    assert np.array_equal(PL.crossing_triangles(P, F), want)


@pytest.mark.parametrize("name", list(CASES))
def test_box_pairs_cover_every_meeting_pair_once_in_any_block_size(name):
    P, F = CASES[name]()
    lo, hi = P[F].min(axis=1), P[F].max(axis=1)
    got = []
    for block in (13, 1000, 10 ** 8):
        blocks = list(PL._box_pairs(lo, hi, block))
        ab = np.vstack([np.stack(x, 1) for x in blocks]) if blocks else np.zeros((0, 2), np.int64)
        assert (ab[:, 0] < ab[:, 1]).all()
        assert len(np.unique(ab, axis=0)) == len(ab)                 # each pair once
        assert all(len(x[0]) <= 2 * block + 64 for x in blocks) or block > 10 ** 7
        got.append(np.unique(ab, axis=0))
    assert all(np.array_equal(got[0], g) for g in got[1:])
    i, j = np.triu_indices(len(F), 1)
    meet = np.all((lo[i] <= hi[j]) & (lo[j] <= hi[i]), axis=1)
    want = np.stack([i[meet], j[meet]], 1)
    have = {tuple(r) for r in got[0].tolist()}
    assert all(tuple(r) in have for r in want.tolist())             # every pair of boxes that meet


def _plain_rows_reference(R, O):
    """The earlier `_without_collapsed`: row by row."""
    pad = R < 0
    rep_ = np.zeros(len(R), bool)
    for i in range(4):
        for j in range(i + 1, 4):
            rep_ |= (R[:, i] == R[:, j]) & ~pad[:, i] & ~pad[:, j]
    if not rep_.any():
        return R, O
    fixed, fo = [], []
    for r, o in zip(R[rep_].tolist(), O[rep_].tolist(), strict=True):
        v = []
        for x in r:
            if x >= 0 and x not in v:
                v.append(x)
        if len(v) >= 3:
            fixed.append(v + [-1] * (4 - len(v)))
            fo.append(o)
    if not fixed:
        return R[~rep_], O[~rep_]
    return np.vstack([R[~rep_], np.array(fixed)]), np.concatenate([O[~rep_], np.array(fo)])


def test_faces_with_a_collapsed_corner_are_made_plain_as_before():
    rng = np.random.default_rng(7)
    R = rng.integers(0, 6, (4000, 4))
    R[rng.random(4000) < 0.4, 3] = -1
    O = np.arange(4000)
    a, ao = PL._without_collapsed(R.copy(), O.copy())          # (it works in place)
    b, bo = _plain_rows_reference(R, O)
    assert np.array_equal(a, b) and np.array_equal(ao, bo)


def _stitch_reference(R, O, patch_of):
    """The earlier stitch (int64, the sorted rows held whole)."""
    R = R.astype(np.int64)
    O = O.astype(np.int64)
    key = np.sort(np.where(R < 0, np.iinfo(np.int64).max, R), axis=1)
    order = np.lexsort(key.T[::-1])
    k = key[order]
    start = np.ones(len(k), bool)
    start[1:] = np.any(k[1:] != k[:-1], axis=1)
    gid = np.cumsum(start) - 1
    size = np.bincount(gid)
    first = order[start]
    gs = size[gid[start]]
    second = np.where(gs >= 2, order[np.minimum(np.where(start)[0] + 1, len(order) - 1)], -1)
    pair = gs == 2
    a, b = first[pair], second[pair]
    inside = O[a] == O[b]
    a, b = a[~inside], b[~inside]
    oa, ob = O[a], O[b]
    row = np.where((oa <= ob)[:, None], R[a], R[b])
    single = first[gs == 1]
    return {"faces": np.vstack([row, R[single]]), "owner": np.concatenate([np.minimum(oa, ob), O[single]]),
            "neighbour": np.concatenate([np.maximum(oa, ob), np.full(len(single), -1)]),
            "patch": np.concatenate([np.full(len(row), -1), patch_of(R[single])])}


@pytest.mark.parametrize("stepped", [False, True])
def test_the_stitch_matches_the_earlier_one(stepped):
    V = np.array([[0, 0, -0.5], [0, 0, 0.5], [0, 5, -0.5], [0, 5, 0.5], [10, 0, 0], [10, 5, 0]], float)
    T = np.array([[0, 4, 5], [0, 5, 2], [1, 3, 5], [1, 5, 4], [0, 2, 3], [0, 3, 1], [0, 1, 4], [2, 5, 3]])[:, [0, 2, 1]]
    st = PL.build(V, T, first=0.01, growth=1.2, n=4)
    if stepped:
        st.layered = np.isin(np.arange(len(T)), [4, 5])
        st.bands = np.array([0, 2, st.n])
    C = st.step_cells()
    nv = len(st.V)

    def patch_of(rows):
        return np.where(((np.where(rows < 0, 0, rows) < nv) | (rows < 0)).all(axis=1), 0, 1)
    tets = np.array([[0, 1, 2, 3], [1, 2, 3, 4], [2, 3, 4, 5]], np.int64)
    R, O = PL._rows_of(tets, C["prisms"], st.split_sides(), C)
    assert R.dtype == np.int32                                      # half the memory of int64
    want = _stitch_reference(R, O, patch_of)
    PL.BLOCK_ROWS, keep = 5, PL.BLOCK_ROWS
    try:
        got = PL.stitch(st.points(), tets, C["prisms"], st.split_sides(), patch_of, C)
    finally:
        PL.BLOCK_ROWS = keep
    for k in ("faces", "owner", "neighbour", "patch"):
        assert np.array_equal(got[k], want[k]), k


def test_the_polymesh_text_is_the_same_characters(tmp_path):
    V, T = _box([0, 0, 0], [4, 4, 4], n=3)
    st = PL.build(V, T, first=0.1, growth=1.2, n=2)
    st.layered[:4] = False                                          # a step, with its hanging points
    st.bands = np.array([0, st.n])
    nv = len(st.V)
    P = st.points() + np.array([1 / 3, 2 / 7, 1e-7])               # digits a short format would lose
    C = st.step_cells()
    PL.BLOCK_ROWS, keep = 7, PL.BLOCK_ROWS                          # many blocks
    try:
        PL.write_polymesh(tmp_path / "pm", P, np.zeros((0, 4)), C["prisms"], st.split_sides(),
                          lambda rows: np.where((rows[:, :3] < nv).all(axis=1), 0, 1), ["body", "top"],
                          ["wall", "patch"], cells=C)
    finally:
        PL.BLOCK_ROWS = keep
    pts = (tmp_path / "pm" / "points").read_text()
    body = pts[pts.index("\n(\n") + 3: pts.rindex(")\n")]
    assert body == "".join(f"({x:.12g} {y:.12g} {z:.12g})\n" for x, y, z in P * 1e-3)
    faces = (tmp_path / "pm" / "faces").read_text()
    rows = faces[faces.index("\n(\n") + 3: faces.rindex(")\n")].splitlines()
    assert all(r == f"{len(v)}({' '.join(v)})" for r in rows for v in [r[r.index("(") + 1:-1].split()])
    mids = {m for v in C["hanging"].values() for m in v}
    assert mids and any(int(x) in mids for r in rows for x in r[r.index("(") + 1:-1].split())   # hanging points written


def _cell_angles_reference(stack):
    """The earlier cell_angles: every level's centres over the whole wall, every face measured."""
    n, T = stack.n, stack.T
    P, ids, lay = stack.points(), stack.column_ids(), stack.layered
    t1, t2, e = PL._pairs(T)
    both = lay[t1] & lay[t2]
    t1, t2, e = t1[both], t2[both], e[both]
    ang, who, skw = [], [], []
    cen = [P[ids[T, k]].mean(axis=1) * 0.5 + P[ids[T, k + 1]].mean(axis=1) * 0.5 for k in range(n)]
    for k in range(n):
        a0, b0, a1, b1 = P[ids[e[:, 0], k]], P[ids[e[:, 1], k]], P[ids[e[:, 0], k + 1]], P[ids[e[:, 1], k + 1]]
        nq = np.cross(b1 - a0, a1 - b0)
        live = np.linalg.norm(nq, axis=1) > 0
        ang.append(np.where(live, PL._angle(nq, cen[k][t2] - cen[k][t1]), 0.0))
        skw.append(np.where(live, PL._skew(np.stack([a0, b0, b1, a1], axis=1), nq, cen[k][t1], cen[k][t2]), 0.0))
        who.append(np.hstack([T[t1], T[t2]]))
    tl = np.where(lay)[0]
    for k in range(n - 1):
        q = P[ids[T[tl], k + 1]]
        nt = np.cross(q[:, 1] - q[:, 0], q[:, 2] - q[:, 0])
        ang.append(PL._angle(nt, cen[k + 1][tl] - cen[k][tl]))
        skw.append(PL._skew(q, nt, cen[k][tl], cen[k + 1][tl]))
        who.append(np.hstack([T[tl], T[tl]]))
    side = np.concatenate([np.full(len(a), i < n) for i, a in enumerate(ang)])
    return np.concatenate(ang), np.vstack(who), side, np.concatenate(skw)


def _bumpy_stack():
    V, T = _grid(14, 12, lambda a, b: [10 * a, 8 * b, 1.5 * np.sin(4 * a) * np.cos(3 * b)])
    st = PL.build(V, T, first=0.05, growth=1.3, n=4)
    st.layered[::7] = False                                         # some bare triangles: steps among the faces
    return st


def test_cell_angles_measure_as_before():
    st = _bumpy_stack()
    got, want = PL.cell_angles(st), _cell_angles_reference(st)
    for g, w in zip(got, want, strict=True):
        assert np.array_equal(g, w)


def test_the_face_check_kept_between_passes_gives_the_numbers_of_a_full_measure():
    st = _bumpy_stack()
    fc = PL._FaceCheck()
    fc.update(st)
    rng = np.random.default_rng(5)
    for _ in range(3):
        nodes = rng.choice(len(st.V), 9, replace=False)
        st.s[nodes] *= 0.7                                          # a pass lowers a few columns
        fc.update(st)
        fresh = PL._FaceCheck()
        fresh.update(st)
        for a, b in zip(fc.real + fc.flat, fresh.real + fresh.flat, strict=True):
            assert np.array_equal(a, b)
        w1, n1, o1 = fc.bad(st.T)
        w2, n2, o2 = fresh.bad(st.T)
        assert n1 == n2 and o1 == o2 and np.array_equal(w1, w2)
    st.layered[3] = False                                           # the layered set changed: measured afresh
    fc.update(st)
    fresh = PL._FaceCheck()
    fresh.update(st)
    assert all(np.array_equal(a, b) for a, b in zip(fc.real, fresh.real, strict=True))


def _sawtooth():
    """A wall of sharp ridges and valleys (convex and concave edges): columns at a ridge lean far and fan out."""
    return _grid(25, 9, lambda a, b: [10 * a, 8 * b, 2.5 * abs(2 * ((3 * a) % 1.0) - 1)])


def _level_reference(stack):
    """LEVEL_FACE_CHECK as first written: every face measured (the earlier cell_angles) on the stack and on it squashed
    flat; the wall nodes of the triangles with a level face past the limits, and how many."""
    ang, who, side, _skw = _cell_angles_reference(stack)
    flat_ang = _cell_angles_reference(replace(stack, s=stack.s * 1e-3))[0]
    lvl = ~side & (ang > PL.LEVEL_ANGLE_MAX) & (ang > flat_ang + PL.CELL_ANGLE_OVER_FLAT)
    return np.unique(who[lvl][:, :3].ravel()), int(lvl.sum())


@pytest.mark.parametrize("limit", [68.0, 40.0, 20.0])
def test_the_level_face_check_kept_between_passes_flags_what_measuring_every_face_flags(limit, monkeypatch):
    # LEVEL_FACE_CHECK inside _FaceCheck: the level faces kept between passes and measured again only next to a
    # changed column flag the same faces and columns as every face measured afresh, and as the check first written
    monkeypatch.setattr(PL, "LEVEL_ANGLE_MAX", limit)
    V, T = _sawtooth()
    st = PL.build(V, T, first=0.2, growth=1.3, n=5)
    st.s[:] = np.where(st.s > 0, 1.0, 0.0)                         # the full stack back: level faces to flag
    fc = PL._FaceCheck()
    fc.update(st)
    rng = np.random.default_rng(11)
    flagged = 0
    for _ in range(4):
        cols, nl = fc.level_bad(st.T)
        want_cols, want_n = _level_reference(st)
        fresh = PL._FaceCheck()
        fresh.update(st)
        fresh_cols, fresh_n = fresh.level_bad(st.T)
        assert nl == want_n == fresh_n
        assert np.array_equal(cols, want_cols) and np.array_equal(cols, fresh_cols)
        flagged += nl
        lower = cols if len(cols) else rng.choice(len(st.V), 9, replace=False)
        st.s[lower] *= PL.PRISM_CUT                                 # a pass lowers the flagged columns
        fc.update(st)
    if limit < 68.0:
        assert flagged > 0
    monkeypatch.setattr(PL, "LEVEL_FACE_CHECK", False)
    cols, nl = fc.level_bad(st.T)
    assert nl == 0 and not len(cols)


class _MeasureEveryFace(PL._FaceCheck):
    """The face check measuring every face on every pass (nothing kept between passes)."""

    def update(self, stack):
        self.s = None
        super().update(stack)


@pytest.mark.parametrize("limit", [68.0, 40.0, 20.0])
def test_route_p_with_the_level_faces_kept_between_passes_builds_what_measuring_every_face_builds(limit,
                                                                                                 monkeypatch):
    monkeypatch.setattr(PL, "LEVEL_ANGLE_MAX", limit)
    for name, (V, T) in (("sawtooth", _sawtooth()), ("box", _box([0, 0, 0], [4, 3, 2], 6))):
        kept = PL.build(V, T, first=0.2, growth=1.3, n=5)
        with monkeypatch.context() as m:
            m.setattr(PL, "_FaceCheck", _MeasureEveryFace)
            every = PL.build(V, T, first=0.2, growth=1.3, n=5)
        assert np.array_equal(kept.s, every.s) and np.array_equal(kept.layered, every.layered)
        assert kept.record == every.record
        if name == "sawtooth" and limit < 68.0:                     # the check did lower columns
            assert sum(v for k, v in kept.record.items() if k.startswith("cell_angle_level_bad_pass_")) > 0


def test_the_step_tables_are_as_before():
    st = _bumpy_stack()
    st.bands = np.array([0, 2, st.n])
    C = st.step_cells()
    # the earlier step triangles, row by row
    t = st.T[st.layered]
    ids, lv, m = st.column_ids(), st.band_levels(), int(st.layered.sum())
    border = {(int(a), int(b)) for a, b in st.border_edges()}
    per = np.array([[(int(x), int(y)) in border for x, y in ((r[0], r[1]), (r[1], r[2]), (r[2], r[0]))]
                    for r in t], dtype=bool).reshape(-1, 3)
    extra, cells = [], []
    for j in np.where(per.any(axis=1))[0]:
        r = t[j]
        for e, (x, y) in enumerate(((r[0], r[1]), (r[1], r[2]), (r[2], r[0]))):
            if per[j, e]:
                for g, g1 in zip(lv[:-1], lv[1:], strict=True):
                    for f in ((ids[x, g], ids[y, g], ids[y, g1]), (ids[x, g], ids[y, g1], ids[x, g1])):
                        if len(set(f)) == 3:
                            extra.append(f)
                            cells.append(C["cell_of"][g * m + j])
    assert len(extra) and np.array_equal(C["extra"], np.array(extra).reshape(-1, 3))
    assert np.array_equal(C["extra_cell"], np.array(cells))
    assert np.array_equal(st.split_sides()[:m], per)
    tri_of_edge = {}
    for t_ in np.where(st.layered)[0]:
        r = st.T[t_]
        for x, y in ((r[0], r[1]), (r[1], r[2]), (r[2], r[0])):
            tri_of_edge[(int(x), int(y))] = t_
    owners = [tri_of_edge[(int(a), int(b))] for a, b in st.border_edges()]
    assert np.array_equal(st._owner_of_directed(st.border_edges()), np.array(owners))


def test_gap_rays_in_worker_processes_give_the_same_distances(monkeypatch):
    V, T = _cat(_box([0, 0, 0], [6, 2, 2], 7), _box([0, 0, 2.3], [6, 2, 4], 7))    # a slot: rays meet the other wall
    D = np.zeros_like(V)
    D[:, 2] = np.where(V[:, 2] > 2.15, -1.0, 1.0)
    one = PL._gap_limits(V, T, D, 3.0)
    monkeypatch.setattr(PL, "GAP_WORKERS", 3)
    monkeypatch.setattr(PL, "GAP_PER_WORKER", 10)
    many = PL._gap_limits(V, T, D, 3.0)
    assert np.isfinite(one).any() and np.array_equal(one, many)


def _stl_header(path, n):
    path.write_bytes(b"\0" * 80 + np.array([n], dtype="<u4").tobytes())


def test_route_p_is_skipped_in_plain_words_where_its_memory_would_not_fit(tmp_path, monkeypatch):
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    _stl_header(tmp_path / BM.SURFACE_STL, 1_000_000)
    spec = {"layers": 5, "estimated_cells": 4_000_000}
    need, cells = BM.p_memory_estimate(1_000_000, 5, 4_000_000)
    assert cells == 9_000_000 and need == pytest.approx(BM.P_MEM_FLOOR + BM.P_MEM_PER_CELL * 9e6)
    monkeypatch.setattr(BM, "tier_room", lambda spec, need=None: (6e9, {}))       # a plan whose machine has 6 GB to spare
    rec: dict = {}
    assert BM.volume(tmp_path, spec, "P", rec) == BM.FAILED
    assert "route P is skipped" in rec["why"] and "1,000,000 wall triangles" in rec["why"]
    assert rec["p_memory_estimate_gb"] > rec["p_memory_room_gb"]
    monkeypatch.setattr(BM, "tier_room", lambda spec, need=None: (60e9, {}))      # 60 GB: it fits
    rec = {}
    assert BM._p_fits(tmp_path, spec, rec) and "why" not in rec


def test_the_stitch_stops_in_plain_words_when_the_fill_made_more_than_fits(monkeypatch):
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    monkeypatch.setattr(BM, "tier_room", lambda spec, need=None: (8e9, {}))
    rec: dict = {}
    assert not BM._stitch_fits(40_000_000, rec, spec={}) and "route P stops here" in rec["why"]
    assert BM._stitch_fits(2_000_000, {}, spec={})


# ------------------------------------------------- LAD-cfd-tmp71: the plan's machine, never the box ----
def test_route_p_plans_on_the_memory_of_the_plans_machine_whatever_box_it_runs_on(tmp_path, monkeypatch):
    from meshpipeline.contracts import mesh_machine as MM
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    from meshpipeline.sandbox import liveness
    _stl_header(tmp_path / BM.SURFACE_STL, 1_000_000)
    monkeypatch.setattr(BM, "HEXCORE", [True])
    got = []
    for box in ((1e9, 14 * 2**30), (1e9, 40 * 2**30), (30e9, 40 * 2**30), None):   # 14 GB, 40 GB, loaded, unknown
        monkeypatch.setattr(liveness, "memory_in_use", lambda b=box: b)
        spec = {"layers": 12, "estimated_cells": 3_000_000}
        rec: dict = {}
        ok = BM._p_fits(tmp_path, spec, rec)
        got.append((ok, spec["layers"], rec.get("p_memory_room_gb"), (rec.get("p_memory_tier") or {}).get("machine")))
    assert len(set(got)) == 1                                      # the same plan on every box
    # a plan of 3 M cells runs on the speed machine (RUN-13): its usable memory is the room
    room, tier = BM.tier_room({"estimated_cells": 3_000_000})
    assert tier["machine"] == MM.SPEED_MACHINE_NAME
    assert room == pytest.approx(MM.USABLE_SHARE * MM.SPEED_MACHINE.memory_gib * 2**30)
    # under the speed rule: the standard machine, less the files it keeps in its memory
    room, tier = BM.tier_room({"estimated_cells": 1_000_000})
    assert tier["machine"] == "standard" and tier["files_gib"] > 0
    assert room == pytest.approx((MM.usable_gib(None) - 1e6 * MM.FLOW_FILE_BYTES_PER_CELL / 2**30) * 2**30, rel=1e-3)


def test_the_stitch_is_checked_on_counts_never_on_the_box(monkeypatch):
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    from meshpipeline.sandbox import liveness
    spec = {"estimated_cells": 1_000_000}
    seen = set()
    for box in ((1e9, 8 * 2**30), (1e9, 64 * 2**30), None):
        monkeypatch.setattr(liveness, "memory_in_use", lambda b=box: b)
        seen.add((BM._stitch_fits(30_000_000, {}, spec=spec), BM._stitch_fits(10_000_000_000, {}, spec=spec)))
    assert seen == {(True, False)}


def test_a_plan_its_machine_cannot_hold_is_priced_one_machine_up_never_a_size_down():
    # LAD-cfd-tmp77: route P's planned memory past the plan's own machine walks the product's machines in order
    from meshpipeline.contracts import mesh_machine as MM
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    spec = {"estimated_cells": 1_000_000}
    room0, t0 = BM.tier_room(spec)
    room1, t1 = BM.tier_room(spec, room0 * 1.5)
    assert room1 >= room0 * 1.5 and t1["holds"] and t1["machines_up"] >= 1 and t1["planned_machine"] == t0["machine"]
    big = MM.USABLE_SHARE * MM.CEILING.memory_gib * 2**30
    room2, t2 = BM.tier_room(spec, big * 2)
    assert room2 == pytest.approx(big) and t2["largest"] and not t2["holds"] and t2["machine"] == MM.CEILING.name
    # the same numbers whatever the box
    import unittest.mock as um

    from meshpipeline.sandbox import liveness
    with um.patch.object(liveness, "memory_in_use", lambda: (1e9, 8 * 2**30)):
        assert BM.tier_room(spec, room0 * 1.5)[0] == room1
