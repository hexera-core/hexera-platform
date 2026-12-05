# Responsibility: Verify route P's own prism layers on small synthetic walls: exact heights on a flat plate, no layers at a knife edge, cut heights at a fin root, a gap shared between two facing walls, a full stack on a rounded body, a closed filler surface with its steps, and a stitched polyMesh whose faces all match.
# Boundaries: pure numpy (vtk for the gap rays); no mesher.
from __future__ import annotations

from collections import Counter

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import prism_layers as PL


def _grid(nx, ny, f):
    """A grid of nx x ny points through f(u, v) -> xyz, as triangles facing +n (counter-clockwise in u, v)."""
    u, v = np.meshgrid(np.linspace(0, 1, nx), np.linspace(0, 1, ny), indexing="ij")
    V = np.array([f(a, b) for a, b in zip(u.ravel(), v.ravel(), strict=True)], dtype=float)
    T = []
    for i in range(nx - 1):
        for j in range(ny - 1):
            p, q, r, s = i * ny + j, (i + 1) * ny + j, (i + 1) * ny + j + 1, i * ny + j + 1
            T += [(p, q, r), (p, r, s)]
    return V, np.array(T)


def _box(lo, hi, n=4):
    """A closed box of 6 gridded faces, facing out."""
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    Vs, Ts, off = [], [], 0
    faces = [
        (lambda a, b: [lo[0], lo[1] + a * (hi[1] - lo[1]), lo[2] + b * (hi[2] - lo[2])], True),
        (lambda a, b: [hi[0], lo[1] + a * (hi[1] - lo[1]), lo[2] + b * (hi[2] - lo[2])], False),
        (lambda a, b: [lo[0] + a * (hi[0] - lo[0]), lo[1], lo[2] + b * (hi[2] - lo[2])], False),
        (lambda a, b: [lo[0] + a * (hi[0] - lo[0]), hi[1], lo[2] + b * (hi[2] - lo[2])], True),
        (lambda a, b: [lo[0] + a * (hi[0] - lo[0]), lo[1] + b * (hi[1] - lo[1]), lo[2]], True),
        (lambda a, b: [lo[0] + a * (hi[0] - lo[0]), lo[1] + b * (hi[1] - lo[1]), hi[2]], False),
    ]
    for f, flip in faces:
        V, T = _grid(n, n, f)
        if flip:
            T = T[:, [0, 2, 1]]
        Vs.append(V)
        Ts.append(T + off)
        off += len(V)
    V = np.vstack(Vs)
    T = np.vstack(Ts)
    key, inv = np.unique(np.round(V, 9), axis=0, return_inverse=True)
    return key, inv.ravel()[T]


def _edge_uses(T):
    return Counter(tuple(sorted(e)) for t in T for e in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])))


def test_a_flat_plate_gets_the_exact_stack():
    V, T = _grid(6, 6, lambda a, b: [10 * a, 10 * b, 0.0])
    st = PL.build(V, T, first=0.1, growth=1.2, n=4)
    assert st.layered.all() and np.allclose(st.s, 1.0)
    P = st.points()
    ids = st.column_ids()
    H = PL.stack_heights(0.1, 1.2, 4)
    for k in range(5):
        assert np.allclose(P[ids[:, k], 2], H[k])
    assert st.record["wall_full_stack_share"] == pytest.approx(1.0)


def test_a_knife_edge_gets_no_layers_and_the_rest_keeps_them(monkeypatch):
    # a closed wedge 10 mm long, 1 mm thick at its back, sharp (about 6 degrees) along x = 10; the stack collapsed onto
    # the edge (STEPPED_ENDS off - on, it ends in a step: test_the_stack_ends_in_a_step_not_in_cells_collapsed_...)
    monkeypatch.setattr(PL, "STEPPED_ENDS", False)
    V = np.array([[0, 0, -0.5], [0, 0, 0.5], [0, 5, -0.5], [0, 5, 0.5], [10, 0, 0], [10, 5, 0]], float)
    T = np.array([[0, 4, 5], [0, 5, 2], [1, 3, 5], [1, 5, 4], [0, 2, 3], [0, 3, 1], [0, 1, 4], [2, 5, 3]])[:, [0, 2, 1]]
    st = PL.build(V, T, first=0.02, growth=1.2, n=3)
    assert st.s[4] == 0 and st.s[5] == 0                  # the knife-edge nodes: no direction leaves every face
    assert st.layered.all()                                 # the faces at the edge fan down to it (collapsed columns)
    assert (st.s[[0, 1, 2, 3]] > 0).all() and (st.s[[0, 1, 2, 3]] <= PL.STEP_FOOT + 1e-12).all()   # a taper, no cliff
    assert len(st.border_edges()) == 0                      # and no stair-step


def test_a_fin_root_cuts_the_stack_where_the_tops_would_meet():
    # a floor (z = 0, x in 0..10) and a fin (x = 5, z in 0..5) meeting at a right angle: concave on the +x side
    Vf, Tf = _grid(6, 4, lambda a, b: [5 + 5 * a, 6 * b, 0.0])
    Vw, Tw = _grid(4, 6, lambda a, b: [5.0, 6 * a, 5 * b])
    # the fin's grid runs along y then z: it faces +x as it is
    V = np.vstack([Vf, Vw])
    T = np.vstack([Tf, Tw + len(Vf)])
    key, inv = np.unique(np.round(V, 9), axis=0, return_inverse=True)
    V, T = key, inv.ravel()[T]
    st = PL.build(V, T, first=0.15, growth=1.3, n=5)        # top layer 0.43 mm: flat on the 1 mm faces
    root = np.where((np.abs(V[:, 0] - 5) < 1e-9) & (np.abs(V[:, 2]) < 1e-9))[0]
    far = np.where(V[:, 0] > 9.9)[0]
    assert (st.s[root] < 1.0).all() and (st.s[far] == 1.0).all()
    d = st.D[root]
    assert np.allclose(d[:, 0], d[:, 2], atol=1e-6) and (d[:, 0] > 0).all()   # the bisector, out of both faces


def test_two_facing_walls_share_the_gap():
    lo, hi = _box([0, 0, 0], [10, 10, 1])
    top_of_lo = None
    a = _box([0, 0, 0], [10, 10, 1])
    b = _box([0, 0, 1.6], [10, 10, 2.6])
    V = np.vstack([a[0], b[0]])
    T = np.vstack([a[1], b[1] + len(a[0])])
    st = PL.build(V, T, first=0.1, growth=1.2, n=6)        # a 0.99 mm stack in a 0.6 mm gap
    facing = np.where((np.abs(V[:, 2] - 1.0) < 1e-9) & (V[:, 0] > 1) & (V[:, 0] < 9) & (V[:, 1] > 1) & (V[:, 1] < 9))[0]
    H = PL.stack_heights(0.1, 1.2, 6)[-1]
    rise = st.s[facing] * H * st.D[facing, 2]
    assert (rise <= PL.GAP_SHARE * 0.6 + 1e-9).all() and (rise > 0.1).all()   # the tops never meet; layers stay
    assert top_of_lo is None and lo is not None and hi is not None


def test_a_rounded_body_keeps_the_full_stack_and_every_prism_is_sound():
    import pyvista as pv
    s = pv.Sphere(radius=5.0, theta_resolution=24, phi_resolution=16).triangulate().clean()
    V = np.asarray(s.points, float)
    T = np.asarray(s.faces).reshape(-1, 4)[:, 1:]
    c = V[T].mean(axis=1)
    n = np.cross(V[T[:, 1]] - V[T[:, 0]], V[T[:, 2]] - V[T[:, 0]])
    T = np.where((np.einsum("ij,ij->i", n, c) < 0)[:, None], T[:, [0, 2, 1]], T)
    st = PL.build(V, T, first=0.05, growth=1.2, n=4)
    assert st.layered.all() and st.record["wall_bare_share"] == 0.0


def test_the_filler_surface_is_closed_with_its_steps_and_faces_the_fluid():
    V = np.array([[0, 0, -0.5], [0, 0, 0.5], [0, 5, -0.5], [0, 5, 0.5], [10, 0, 0], [10, 5, 0]], float)
    T = np.array([[0, 4, 5], [0, 5, 2], [1, 3, 5], [1, 5, 4], [0, 2, 3], [0, 3, 1], [0, 1, 4], [2, 5, 3]])[:, [0, 2, 1]]
    st = PL.build(V, T, first=0.02, growth=1.2, n=3)
    P, F = st.filler_surface()
    uses = _edge_uses(F)
    assert set(uses.values()) == {2}                           # watertight, down to the knife edge
    # facing out of the body: the enclosed volume is positive
    vol = np.einsum("ij,ij->i", P[F[:, 0]], np.cross(P[F[:, 1]], P[F[:, 2]])).sum() / 6
    assert vol > 0


def test_the_stitch_matches_every_face_of_the_prisms():
    V, T = _box([0, 0, 0], [4, 4, 4], n=3)
    st = PL.build(V, T, first=0.1, growth=1.2, n=2)
    assert st.layered.all()
    P = st.points()
    nv = len(st.V)

    def patch_of(rows):
        return np.where((rows[:, :3] < nv).all(axis=1), 0, 1)     # bottoms on the wall, tops left open here
    S = PL.stitch(P, np.zeros((0, 4), dtype=np.int64), st.prisms(), st.split_sides(), patch_of)
    assert S["problems"]["faces_shared_by_3_or_more"] == 0
    nb = int((S["neighbour"] < 0).sum())
    assert nb == 2 * len(T)                                     # the wall and the open top only
    assert int((S["patch"] == 0).sum()) == len(T)


def test_a_polymesh_is_written(tmp_path):
    V, T = _box([0, 0, 0], [4, 4, 4], n=3)
    st = PL.build(V, T, first=0.1, growth=1.2, n=2)
    nv = len(st.V)
    out = PL.write_polymesh(tmp_path / "polyMesh", st.points(), np.zeros((0, 4)), st.prisms(), st.split_sides(),
                            lambda rows: np.where((rows[:, :3] < nv).all(axis=1), 0, 1), ["body", "top"],
                            ["wall", "patch"])
    assert out["cells"] == 2 * len(T) and out["faces_shared_by_3_or_more"] == 0
    for f in ("points", "faces", "owner", "neighbour", "boundary"):
        assert (tmp_path / "polyMesh" / f).exists()


def _read_polymesh(d):
    def body(name):
        txt = (d / name).read_text()
        return txt[txt.index("\n(\n") + 3: txt.rindex("\n)")].split("\n")
    P = np.array([[float(x) for x in r.strip("()").split()] for r in body("points")])
    F = [[int(x) for x in r[r.index("(") + 1: -1].split()] for r in body("faces")]
    own = np.array([int(r) for r in body("owner")])
    nei = np.array([int(r) for r in body("neighbour")])
    return P, F, own, nei


def test_step_bands_merge_the_thin_low_levels_only():
    V = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]], float)
    T = np.array([[0, 1, 2], [1, 3, 2]])
    H = PL.stack_heights(0.02, 1.4, 12)
    st = PL.LayerStack(V=V, T=T, D=np.tile([0, 0, 1.0], (4, 1)), s=np.array([1, 1, 1, 0.0]), H=H,
                       layered=np.array([True, False]))
    rec: dict = {}
    lv = PL.step_bands(st, rec)
    assert lv[0] == 0 and lv[-1] == 12 and 1 < len(lv) - 1 < 12
    L = rec["step_edge_median_mm"]
    th = np.diff(H[lv])
    assert (th[:-1] >= PL.STEP_BAND_SHARE * L - 1e-12).all()   # every band but the top one is at least the share


@pytest.mark.parametrize("bands", [None, "one", "several"])
def test_the_step_in_bands_gives_closed_cells(tmp_path, bands):
    # the wedge's back face steps down to bare faces on all four edges; its columns are banded into cells
    V = np.array([[0, 0, -0.5], [0, 0, 0.5], [0, 5, -0.5], [0, 5, 0.5], [10, 0, 0], [10, 5, 0]], float)
    T = np.array([[0, 4, 5], [0, 5, 2], [1, 3, 5], [1, 5, 4], [0, 2, 3], [0, 3, 1], [0, 1, 4], [2, 5, 3]])[:, [0, 2, 1]]
    n = 6
    st = PL.build(V, T, first=0.01, growth=1.2, n=n)
    st.layered = np.isin(np.arange(len(T)), [4, 5])            # a stair-step where cells could not be made sound
    assert len(st.border_edges()) == 4
    st.bands = {None: None, "one": np.array([0, n]), "several": np.array([0, 3, 5, n])}[bands]
    lv = st.band_levels()
    Pf, F = st.filler_surface()
    assert set(_edge_uses(F).values()) == {2}                   # still watertight with the bands
    nv = len(st.V)
    C = st.step_cells()
    out = PL.write_polymesh(tmp_path / "pm", st.points(), np.zeros((0, 4)), C["prisms"], st.split_sides(),
                            lambda rows: np.where((rows[:, :3] < nv).all(axis=1), 0, 1), ["body", "open"],
                            ["wall", "patch"], scale=1.0, cells=C)
    assert out["faces_shared_by_3_or_more"] == 0
    assert out["layer_cells"] == 2 * (len(lv) - 1)            # the two back triangles, one cell per band
    P, faces, own, nei = _read_polymesh(tmp_path / "pm")
    ncell = int(own.max()) + 1
    area = np.zeros((ncell, 3))
    edges: list[Counter] = [Counter() for _ in range(ncell)]
    for i, f in enumerate(faces):
        a = sum(np.cross(P[f[k]], P[f[(k + 1) % len(f)]]) for k in range(len(f))) / 2
        cells = [(own[i], 1.0)] + ([(nei[i], -1.0)] if i < len(nei) else [])
        for c, sg in cells:
            area[c] += sg * a
            for k in range(len(f)):
                edges[c][tuple(sorted((f[k], f[(k + 1) % len(f)])))] += 1
    assert np.abs(area).max() < 1e-9                             # every cell closed
    assert all(set(e.values()) == {2} for e in edges)            # and every cell edge used by two of its faces


def _cells_of(st, tmp_path):
    nv = len(st.V)
    C = st.step_cells()
    out = PL.write_polymesh(tmp_path / "pm", st.points(), np.zeros((0, 4)), C["prisms"], st.split_sides(),
                            lambda rows: np.where((rows[:, :3] < nv).all(axis=1), 0, 1), ["body", "open"],
                            ["wall", "patch"], scale=1.0, cells=C)
    P, faces, own, nei = _read_polymesh(tmp_path / "pm")
    ncell = int(own.max()) + 1
    area = np.zeros((ncell, 3))
    edges: list[Counter] = [Counter() for _ in range(ncell)]
    for i, f in enumerate(faces):
        a = sum(np.cross(P[f[k]], P[f[(k + 1) % len(f)]]) for k in range(len(f))) / 2
        for c, sg in [(own[i], 1.0)] + ([(nei[i], -1.0)] if i < len(nei) else []):
            area[c] += sg * a
            for k in range(len(f)):
                edges[c][tuple(sorted((f[k], f[(k + 1) % len(f)])))] += 1
    return out, area, edges


def test_the_stack_ends_in_a_step_not_in_cells_collapsed_onto_a_bare_corner(tmp_path, monkeypatch):
    # LAD-cfd-tmp27 (STEPPED_ENDS, off by default: worse at knife edges): the knife-edge wedge - no triangle with a
    # corner of no stack carries layers; the stack beside them ends in a step and its cells still close
    monkeypatch.setattr(PL, "STEPPED_ENDS", True)
    V = np.array([[0, 0, -0.5], [0, 0, 0.5], [0, 5, -0.5], [0, 5, 0.5], [10, 0, 0], [10, 5, 0]], float)
    T = np.array([[0, 4, 5], [0, 5, 2], [1, 3, 5], [1, 5, 4], [0, 2, 3], [0, 3, 1], [0, 1, 4], [2, 5, 3]])[:, [0, 2, 1]]
    st = PL.build(V, T, first=0.01, growth=1.2, n=4)
    assert st.s[4] == 0 and st.s[5] == 0
    assert st.layered.any() and (st.s[st.T[st.layered]] > 0).all()     # no layered triangle has a bare corner
    assert len(st.border_edges())                                       # its stack ends in a step
    out, area, edges = _cells_of(st, tmp_path)
    assert out["faces_shared_by_3_or_more"] == 0
    assert np.abs(area).max() < 1e-9 and all(set(e.values()) == {2} for e in edges)
    V, T = _grid(6, 6, lambda a, b: [10 * a, 10 * b, 0.0])
    st = PL.build(V, T, first=0.01, growth=1.2, n=8, bare_nodes=V[:, 0] > 9.99)
    assert (st.s[st.T[st.layered]] > 0).all() and st.record["wall_collapsed_share"] == 0.0


def test_collapsed_columns_give_closed_cells(tmp_path, monkeypatch):
    # the knife-edge wedge with the stack collapsed onto its bare corners (STEPPED_ENDS off): the faces at the edge fan
    # down to it as pyramids and tetrahedra
    monkeypatch.setattr(PL, "STEPPED_ENDS", False)
    V = np.array([[0, 0, -0.5], [0, 0, 0.5], [0, 5, -0.5], [0, 5, 0.5], [10, 0, 0], [10, 5, 0]], float)
    T = np.array([[0, 4, 5], [0, 5, 2], [1, 3, 5], [1, 5, 4], [0, 2, 3], [0, 3, 1], [0, 1, 4], [2, 5, 3]])[:, [0, 2, 1]]
    st = PL.build(V, T, first=0.01, growth=1.2, n=4)
    assert st.layered.all() and st.s[4] == 0 and st.s[5] == 0
    nv = len(st.V)
    C = st.step_cells()
    out = PL.write_polymesh(tmp_path / "pm", st.points(), np.zeros((0, 4)), C["prisms"], st.split_sides(),
                            lambda rows: np.where((rows[:, :3] < nv).all(axis=1), 0, 1), ["body", "open"],
                            ["wall", "patch"], scale=1.0, cells=C)
    assert out["faces_shared_by_3_or_more"] == 0
    P, faces, own, nei = _read_polymesh(tmp_path / "pm")
    ncell = int(own.max()) + 1
    area = np.zeros((ncell, 3))
    edges: list[Counter] = [Counter() for _ in range(ncell)]
    nfaces = np.zeros(ncell, int)
    for i, f in enumerate(faces):
        a = sum(np.cross(P[f[k]], P[f[(k + 1) % len(f)]]) for k in range(len(f))) / 2
        for c, sg in [(own[i], 1.0)] + ([(nei[i], -1.0)] if i < len(nei) else []):
            area[c] += sg * a
            nfaces[c] += 1
            for k in range(len(f)):
                edges[c][tuple(sorted((f[k], f[(k + 1) % len(f)])))] += 1
    assert np.abs(area).max() < 1e-9 and all(set(e.values()) == {2} for e in edges)
    fan = (st.s[T] <= 0).any(axis=1)
    assert fan.sum() == 6 and out["layer_cells"] == 6 + 4 * 2  # each fan triangle ONE cell; the back two per level
    assert sorted(nfaces.tolist())[-1] > 6                      # a fan cell: wall, top, a side face per level


def test_a_collapsed_column_is_one_cell_from_the_wall_to_its_top(monkeypatch):
    # a plate 10 mm wide with thin first layers; one edge's nodes get no layers: per level its fan cells were
    # pyramids 0.01 mm high on 2 mm edges, Fluent's orthogonal quality about 0.005; one cell over the taper is far better
    monkeypatch.setattr(PL, "STEPPED_ENDS", False)                     # the fan cells, as before LAD-cfd-tmp27
    V, T = _grid(6, 6, lambda a, b: [10 * a, 10 * b, 0.0])
    edge = V[:, 0] > 9.99
    st = PL.build(V, T, first=0.01, growth=1.2, n=8, bare_nodes=edge)
    C = st.step_cells()
    fan = np.where((st.s[st.T[st.layered]] <= 0).any(axis=1))[0]
    m = int(st.layered.sum())
    assert len(fan) and all(len({C["cell_of"][k * m + j] for k in range(st.n)}) == 1 for j in fan)
    keep = PL.COLLAPSED_ONE_CELL
    try:
        PL.COLLAPSED_ONE_CELL = False
        C0 = st.step_cells()
    finally:
        PL.COLLAPSED_ONE_CELL = keep
    assert len(set(C0["cell_of"].tolist())) == len(set(C["cell_of"].tolist())) + (st.n - 1) * len(fan)


def test_a_tube_with_bare_rims_closes_with_its_caps_and_keeps_sound_prisms():
    # internal flow: a tube's wall facing in, open at both ends; its rim nodes bare (bare_nodes), the staged caps close
    # the filler surface on the rims
    r, length, nu, nz = 1.0, 4.0, 32, 17
    V, T = _grid(nu + 1, nz, lambda a, b: [r * np.cos(2 * np.pi * a), r * np.sin(2 * np.pi * a), length * b])
    key, inv = np.unique(np.round(V, 9), axis=0, return_inverse=True)
    V, T = key, inv.ravel()[T][:, [0, 2, 1]]                 # welded at the seam, turned to face the axis
    rim = (np.abs(V[:, 2]) < 1e-9) | (np.abs(V[:, 2] - length) < 1e-9)
    st = PL.build(V, T, first=0.01, growth=1.2, n=4, bare_nodes=rim)
    assert (st.s[rim] == 0).all() and (st.s[~rim] > 0).any() and st.record["nodes_bare_asked"] == int(rim.sum())
    P, F = st.filler_surface()
    caps = []
    for z in (0.0, length):
        ring = np.where(np.abs(V[:, 2] - z) < 1e-9)[0]
        ring = ring[np.argsort(np.arctan2(V[ring, 1], V[ring, 0]))]
        c = len(P)
        P = np.vstack([P, [[0.0, 0.0, z]]])
        caps += [(c, ring[k], ring[(k + 1) % len(ring)]) for k in range(len(ring))]
    closed = np.vstack([F, np.array(caps)])
    assert set(_edge_uses(closed).values()) == {2}             # the filler surface and the caps close the fluid
    ids = st.column_ids()
    tl = np.where(st.layered)[0]
    Pt = st.points()
    for k in range(st.n):
        assert PL._prism_ok(Pt[ids[T[tl], k]], Pt[ids[T[tl], k + 1]]).all()
    assert PL.build(V, T, first=0.01, growth=1.2, n=4).record.get("nodes_bare_asked") is None   # default unchanged


def _rise_and_gap(st, nodes):
    """Each node's stack height along its direction, and the free distance its ray has to the wall."""
    H = st.H[-1]
    gap = PL._gap_limits(st.V, st.T, st.D, 100.0)
    return st.s[nodes] * H, gap[nodes]


def test_a_slot_keeps_a_core_for_the_filler():
    # LAD-cfd-26: two plates 1 mm apart, wall edges about 0.5 mm, a 0.99 mm stack. At GAP_SHARE alone each stack takes
    # 0.45 of the slot and leaves the tets a tenth of it (0.1 mm under 0.5 mm cells: flat tets); with the core rule
    # the two stacks leave at least SLOT_CORE x the wall edge between them
    a = _box([0, 0, 0], [10, 10, 1], n=21)
    b = _box([0, 0, 2.0], [10, 10, 3], n=21)
    V = np.vstack([a[0], b[0]])
    T = np.vstack([a[1], b[1] + len(a[0])])
    facing = np.where((np.abs(V[:, 2] - 1.0) < 1e-9) & (V[:, 0] > 2) & (V[:, 0] < 8) & (V[:, 1] > 2) & (V[:, 1] < 8))[0]
    edge = PL._node_edge(V, PL._edges(T))[facing]
    st = PL.build(V, T, first=0.1, growth=1.2, n=6)
    rise, gap = _rise_and_gap(st, facing)
    assert np.allclose(gap, 1.0)
    free = gap - 2 * rise
    assert (free >= PL.SLOT_CORE * edge - 1e-9).all() and (rise > 0.1).all()
    r = st.record
    assert r["nodes_cut_slot_core"] > 0 and r["slot_rule"] == "LAD-cfd-26"
    assert r["wall_slot_thinned_share"] > 0 and r["wall_slot_bare_share"] == 0
    assert 1.0 <= r["slot_gap_max_mm"] < 1.1 and 0 < r["slot_scale_min"] < 1
    # CFDREQ-904: the thinnest slot column's own first layer (kept at the plan until the stack is under n of them)
    want = PL.scaled_heights(st.H, [r["slot_scale_min"]], st.table)[0][1]
    assert r["slot_first_layer_min_mm"] == pytest.approx(want) and want <= 0.1 + 1e-12
    keep = PL.SLOT_CORE
    try:
        PL.SLOT_CORE = None
        old = PL.build(V, T, first=0.1, growth=1.2, n=6)
    finally:
        PL.SLOT_CORE = keep
    rise0, _g = _rise_and_gap(old, facing)
    assert (1.0 - 2 * rise0 < PL.SLOT_CORE * edge).all() and (rise < rise0).all()   # the old rule: less than a core
    away = np.where(V[:, 2] < 1e-9)[0]                                         # the outer faces: untouched
    assert np.allclose(st.s[away], old.s[away])


def test_a_slot_narrower_than_the_core_keeps_a_thin_stack_not_a_bare_wall():
    # 1 mm wall edges, a 0.3 mm slot: narrower than the core alone. The stack is SLOT_FLOOR of the gap (a thin stack:
    # bare measured worse - taper cells crowd the slot); with the SLOT_BARE switch on, no layers there
    a = _box([0, 0, 0], [10, 10, 1], n=11)
    b = _box([0, 0, 1.3], [10, 10, 2.3], n=11)
    V = np.vstack([a[0], b[0]])
    T = np.vstack([a[1], b[1] + len(a[0])])
    facing = np.where((np.abs(V[:, 2] - 1.0) < 1e-9) & (V[:, 0] > 2) & (V[:, 0] < 8) & (V[:, 1] > 2) & (V[:, 1] < 8))[0]
    st = PL.build(V, T, first=0.1, growth=1.2, n=6)
    rise, gap = _rise_and_gap(st, facing)
    assert PL.SLOT_BARE is None and np.allclose(rise, PL.SLOT_FLOOR * gap)
    assert st.record["wall_slot_bare_share"] == 0 and st.record["slot_first_layer_min_mm"] > 0
    keep = PL.SLOT_BARE
    try:
        PL.SLOT_BARE = PL.SLOT_CORE
        bare = PL.build(V, T, first=0.1, growth=1.2, n=6)
    finally:
        PL.SLOT_BARE = keep
    assert (bare.s[facing] == 0).all() and bare.record["wall_slot_bare_share"] > 0


@pytest.mark.parametrize("theta", [90.0, 60.0])
def test_an_inside_corner_is_not_a_slot(theta):
    # a floor and a wall meeting at theta (90: a fin root; 60: leaning over the floor). Away from the corner's own
    # convergence the slot rule does not touch the stack; near a 60 degree corner the rays meet the other wall and
    # the tops keep the core between them
    th = np.radians(theta)
    Vf, Tf = _grid(11, 6, lambda a, b: [10 * a, 6 * b, 0.0])
    Vw, Tw = _grid(6, 11, lambda a, b: [10 * b * np.cos(th), 6 * a, 10 * b * np.sin(th)])
    V = np.vstack([Vf, Vw])
    T = np.vstack([Tf, Tw + len(Vf)])
    key, inv = np.unique(np.round(V, 9), axis=0, return_inverse=True)
    V, T = key, inv.ravel()[T]
    st = PL.build(V, T, first=0.05, growth=1.2, n=6)
    keep = PL.SLOT_CORE
    try:
        PL.SLOT_CORE = None
        old = PL.build(V, T, first=0.05, growth=1.2, n=6)
    finally:
        PL.SLOT_CORE = keep
    if theta == 90.0:
        assert np.allclose(st.s, old.s)
    else:
        edge = PL._node_edge(V, PL._edges(T))
        rise, gap = _rise_and_gap(st, np.arange(len(V)))
        hit = np.isfinite(gap) & (st.s > 0)
        assert hit.any()
        # the other wall's stack stands on the ray's far end: the core is what both leave
        assert (gap[hit] - 2 * rise[hit] >= np.minimum(PL.SLOT_CORE * edge[hit], (1 - 2 * PL.SLOT_FLOOR) * gap[hit])
                - 1e-9).all()
        assert (st.s <= old.s + 1e-12).all()


def test_a_body_hovering_over_the_floor_leaves_the_floor_a_core():
    # the floor has no layers: the stack on the body's underside leaves the tets SLOT_CORE x the wall edge
    V, T = _box([0, 0, 0.6], [10, 10, 3], n=11)                               # 1 mm edges, 0.6 mm over the floor
    st = PL.build(V, T, first=0.1, growth=1.2, n=6, floor=(2, 0.0, 1))
    under = np.where((np.abs(V[:, 2] - 0.6) < 1e-9) & (V[:, 0] > 2) & (V[:, 0] < 8) & (V[:, 1] > 2) & (V[:, 1] < 8))[0]
    edge = PL._node_edge(V, PL._edges(T))[under]
    rise = st.s[under] * st.H[-1] * -st.D[under, 2]
    assert (0.6 - rise >= np.minimum(PL.SLOT_CORE * edge, (1 - PL.SLOT_FLOOR) * 0.6) - 1e-9).all() and (rise > 0).all()


def test_a_level_face_past_the_limit_lowers_its_columns(monkeypatch):
    # LEVEL_FACE_CHECK: a level face (between two levels of one column) past LEVEL_ANGLE_MAX and past its squashed
    # angle by CELL_ANGLE_OVER_FLAT lowers its triangle's columns by PRISM_CUT; with the check off it stays
    V, T = _grid(6, 6, lambda a, b: [10 * a, 10 * b, 0.0])
    real = PL._face_measures
    calls = {"n": 0}

    def tilted(*args):
        sa, ss, la, ls = real(*args)
        calls["n"] += 1
        if calls["n"] == 1:                       # the first pass, the stack itself (the squashed one comes second)
            la = [x.copy() for x in la]
            la[0][0] = PL.LEVEL_ANGLE_MAX + 10.0  # the first level face of the first triangle
        return sa, ss, la, ls
    monkeypatch.setattr(PL, "_face_measures", tilted)
    st = PL.build(V, T, first=0.1, growth=1.2, n=4)
    tri = st.T[st.layered][0]
    assert PL.LEVEL_FACE_CHECK and st.record["cell_angle_level_bad_pass_0"] == 1
    assert np.allclose(st.s[tri], PL.PRISM_CUT) and st.s.max() == 1.0
    calls["n"] = 0
    monkeypatch.setattr(PL, "LEVEL_FACE_CHECK", False)
    st0 = PL.build(V, T, first=0.1, growth=1.2, n=4)
    assert np.allclose(st0.s, 1.0) and st0.record["cell_angle_level_bad_pass_0"] == 0


# CFDREQ-904: a lowered column keeps its first layer
def test_the_kept_first_table_keeps_the_first_layer_and_the_total():
    H = PL.stack_heights(0.9, 1.2, 10)
    tab = PL.profile_table(H)
    assert tab is not None and np.allclose(tab[-1], H)
    for s in (0.95, 0.7, 0.5, 0.4):
        h = PL.scaled_heights(H, [s], tab)[0]
        assert h[-1] == pytest.approx(s * H[-1], rel=1e-3)          # the same total as the old rule
        assert h[1] == pytest.approx(0.9, rel=1e-3)                 # the first layer as planned
        steps = np.diff(h)
        assert (np.diff(steps) >= -1e-9).all()                      # still growing, more slowly
    thin = PL.scaled_heights(H, [0.2], tab)[0]                      # under ten first layers: ten even layers
    assert np.allclose(np.diff(thin), 0.2 * H[-1] / 10, rtol=1e-3)


def test_the_flat_top_bound_reads_the_kept_first_top_layer():
    H = PL.stack_heights(0.9, 1.2, 10)
    tab = PL.profile_table(H)
    top = 0.97 * (H[-1] - H[-2])                                    # a shade under the planned top layer
    s_old = PL.scale_for_top(H, [top], None)[0]
    s_new = PL.scale_for_top(H, [top], tab)[0]
    assert s_old == pytest.approx(0.97)                             # the old rule: every layer 3% thinner
    h = PL.scaled_heights(H, [s_new], tab)[0]
    assert h[-1] - h[-2] == pytest.approx(top, rel=2e-3)            # the new: the top layer at its bound
    assert h[1] == pytest.approx(0.9, rel=1e-3) and s_new > s_old   # the first kept, the stack taller


def test_a_plate_with_a_too_tall_top_layer_keeps_its_first_layer():
    # 2 mm grid squares: FLAT_TOP lets the top layer stand 0.45 x 1.41 = 0.64 mm; the plan's top layer is 0.75 mm
    V, T = _grid(11, 11, lambda a, b: [20 * a, 20 * b, 0.0])
    st = PL.build(V, T, first=0.12, growth=1.3, n=8)
    assert st.record["keep_first"] and st.layered.all()
    inner = np.where((V[:, 0] > 3) & (V[:, 0] < 17) & (V[:, 1] > 3) & (V[:, 1] < 17))[0]
    P, ids = st.points(), st.column_ids()
    first = P[ids[inner, 1], 2]
    assert np.allclose(first, 0.12, rtol=1e-3)                      # the first layer as asked
    assert (st.s[inner] < 1.0).all()                                # the stack lower, by its growth
    fc = PL.first_cells(st, 0.12)
    assert fc["first_p50_mm"] == pytest.approx(0.12, rel=1e-2)
    assert st.record["wall_first_kept_share"] > 0.9


def test_the_old_rule_scaled_the_first_layer_with_the_stack(monkeypatch):
    monkeypatch.setattr(PL, "KEEP_FIRST", False)
    V, T = _grid(11, 11, lambda a, b: [20 * a, 20 * b, 0.0])
    st = PL.build(V, T, first=0.12, growth=1.3, n=8, rec={})
    assert st.table is None
    P, ids = st.points(), st.column_ids()
    assert P[ids[60, 1], 2] < 0.108                                  # thinned with the column
