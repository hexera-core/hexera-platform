# The plate builder (shell_plate_build): a flat face built directly in sections from its outline, its holes and the
# cell size. Every shape here is made up - nothing from any real part.
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines.gmsh import shell_plate_build as SPB

H = 3.0


def _line(a, b, sp):
    a, b = np.asarray(a, float), np.asarray(b, float)
    n = max(1, int(round(np.linalg.norm(b - a) / sp)))
    return [a + (b - a) * i / n for i in range(n)]


def _poly(pts, sp=2.5):
    out = []
    for a, b in zip(pts, pts[1:] + pts[:1]):
        out += _line(a, b, sp)
    return np.asarray(out)


def _circle(c, r, sp=2.5):
    n = max(12, int(round(2 * np.pi * r / sp)))
    t = np.arange(n) * 2 * np.pi / n
    return np.asarray(c) + r * np.stack([np.cos(t), np.sin(t)], axis=1)


def _slot(c, half_len, r, sp=2.0):
    n = max(6, int(round(np.pi * r / sp)))
    t = np.linspace(-np.pi / 2, np.pi / 2, n + 1)
    a = np.stack([half_len + r * np.cos(t), r * np.sin(t)], axis=1)
    side = np.asarray(_line((half_len, r), (-half_len, r), sp))[1:]
    return np.asarray(c) + np.vstack([a, side, -a, -side])


def _plate(outline, holes):
    U, loops = [], []
    for Q in [outline, *holes]:
        loops.append(np.arange(len(U), len(U) + len(Q)))
        U += list(Q)
    return np.asarray(U), loops


def _shape(name: str, sp: float = 2.5):
    if name == "rect":      # a rectangle, an off-centre bore, corner bolt holes
        return _plate(_poly([(0, 0), (140, 0), (140, 90), (0, 90)], sp),
                      [_circle((85, 45), 24, 3.0), _circle((12, 12), 3.2, 1.7), _circle((12, 78), 3.2, 1.7),
                       _circle((128, 12), 3.2, 1.7), _circle((128, 78), 3.2, 1.7), _circle((30, 45), 4.0, 2.0)])
    if name == "flange":    # a round flange: a bore, six bolt holes in the band
        return _plate(_circle((0, 0), 62, sp), [_circle((0, 0), 34, 3.0)] + [
            _circle((48 * np.cos(a), 48 * np.sin(a)), 3.5, 1.8) for a in np.arange(6) * np.pi / 3 + 0.3])
    if name == "bracket":   # an L bracket, three bolt holes, no bore
        return _plate(_poly([(0, 0), (110, 0), (110, 34), (36, 34), (36, 96), (0, 96)], sp),
                      [_circle((92, 17), 3.5, 1.8), _circle((18, 17), 3.5, 1.8), _circle((18, 80), 3.5, 1.8)])
    if name == "gusset":    # a slanted side, a bore near one end, two holes
        return _plate(_poly([(0, 0), (150, 0), (150, 40), (60, 110), (0, 110)], sp),
                      [_circle((45, 60), 26, 3.0), _circle((130, 18), 3.2, 1.7), _circle((100, 18), 3.2, 1.7)])
    if name == "slots":     # a slot, a hole close to it, two holes close together
        return _plate(_poly([(0, 0), (150, 0), (150, 80), (0, 80)], sp),
                      [_slot((40, 40), 12, 5.0), _circle((70, 40), 3.2, 1.7), _circle((110, 30), 3.2, 1.7),
                       _circle((110, 40.4), 3.2, 1.7)])
    if name == "strip":     # a narrow strip, two holes nearly as wide as it
        return _plate(_poly([(0, 0), (150, 0), (150, 11), (0, 11)], sp), [_circle((40, 5.5), 3.2, 1.7), _circle((110, 5.5), 3.2, 1.7)])
    raise KeyError(name)


def _check_whole(res, U, loops):
    """Every cell the right way round; every edge inside shared by two cells; the free edges are the outline and the
    holes' rims, each as one closed loop."""
    P, cells = res["P"], res["cells"]
    cnt: dict = {}
    for c in cells:
        assert len(c) in (3, 4) and len(set(c)) == len(c)
        V = P[c]
        assert 0.5 * float(np.sum(V[:, 0] * np.roll(V[:, 1], -1) - np.roll(V[:, 0], -1) * V[:, 1])) > 0
        for a, b in zip(c, c[1:] + c[:1]):
            cnt[frozenset((a, b))] = cnt.get(frozenset((a, b)), 0) + 1
    assert max(cnt.values()) == 2
    free = [tuple(e) for e, n in cnt.items() if n == 1]
    deg: dict = {}
    for a, b in free:
        deg[a] = deg.get(a, 0) + 1
        deg[b] = deg.get(b, 0) + 1
    assert set(deg.values()) == {2}
    nxt: dict = {}
    for a, b in free:
        nxt.setdefault(a, []).append(b)
        nxt.setdefault(b, []).append(a)
    seen, n_loops = set(), 0
    for s in nxt:
        if s in seen:
            continue
        n_loops += 1
        stack = [s]
        while stack:
            v = stack.pop()
            if v not in seen:
                seen.add(v)
                stack += nxt[v]
    assert n_loops == len(loops)
    # the plate's area is the outline's less the holes' (to a cell or so: round holes are polygons either way)
    def area(V):
        return abs(0.5 * float(np.sum(V[:, 0] * np.roll(V[:, 1], -1) - np.roll(V[:, 0], -1) * V[:, 1])))
    want = area(U[loops[0]]) - sum(area(U[lp]) for lp in loops[1:])
    got = sum(area(P[c]) for c in cells)
    assert got == pytest.approx(want, rel=0.02)


@pytest.mark.parametrize("name,most_triangles", [("rect", 0), ("flange", 0), ("bracket", 0), ("gusset", 8), ("slots", 0),
                                                 ("strip", 0)])
def test_free_plate_is_whole_and_nearly_all_quads(name, most_triangles):
    U, loops = _shape(name)
    res = SPB.build_plate(U, loops, H)
    st = res["stats"]
    assert st["verdict"] == "ok", st
    assert st["folded"] == 0 and st["open_edges_inside"] == 0
    assert st["triangles"] <= most_triangles, st
    assert st["holes_ringed"] + len([1 for s in res["said"] if "rows;" in s]) >= len(loops) - 1
    assert st["of_those_without_a_box"] == 0
    _check_whole(res, U, loops)


@pytest.mark.parametrize("name,most_triangles", [("rect", 0), ("flange", 0), ("bracket", 0), ("slots", 0)])
def test_shared_outline_keeps_its_nodes_exactly(name, most_triangles):
    U, loops = _shape(name, sp=3.0)
    res = SPB.build_plate(U, loops, H, keep=[0])
    st = res["stats"]
    assert st["verdict"] == "ok", st
    assert st["triangles"] <= most_triangles, st
    ids = res["given"][0]
    assert len(ids) == len(loops[0]) and len(set(ids)) == len(ids)
    assert np.abs(res["P"][ids] - U[loops[0]]).max() == 0.0
    # ... and the outline's edges are the plate's own free edges, in order, with nothing between
    cnt: dict = {}
    for c in res["cells"]:
        for a, b in zip(c, c[1:] + c[:1]):
            cnt[frozenset((a, b))] = cnt.get(frozenset((a, b)), 0) + 1
    assert all(cnt.get(frozenset((a, b))) == 1 for a, b in zip(ids, ids[1:] + ids[:1]))
    _check_whole(res, U, loops)


def test_a_count_that_does_not_fit_costs_triangles_never_a_broken_edge():
    # the outline's nodes are far finer than the cells asked: its nodes are still kept exactly, or the verdict says no
    U, loops = _shape("gusset", sp=1.9)
    res = SPB.build_plate(U, loops, H, keep=[0])
    if res["stats"]["verdict"] == "ok":
        ids = res["given"][0]
        assert np.abs(res["P"][ids] - U[loops[0]]).max() == 0.0
        _check_whole(res, U, loops)
    else:
        assert res["stats"]["verdict"].startswith("keep the first mesh: ")


def _grid_face(nx=40, ny=26, hole=(20, 13), z=0.0):
    """A flat first mesh, made up: an nx x ny grid of 3 mm quads with a 2 x 2 hole cut in it, plus a strip of quads
    along its top edge on another face (so the top edge is shared)."""
    ids = {}
    X = []

    def node(i, j):
        if (i, j) not in ids:
            ids[(i, j)] = len(X)
            X.append((3.0 * i, 3.0 * j, z))
        return ids[(i, j)]

    Q, F = [], []
    for i in range(nx):
        for j in range(ny + 2):
            if hole[0] - 1 <= i < hole[0] + 1 and hole[1] - 1 <= j < hole[1] + 1:
                continue
            Q.append([node(i, j), node(i + 1, j), node(i + 1, j + 1), node(i, j + 1)])
            F.append(0 if j < ny else 1)
    return np.asarray(X), np.asarray(Q), np.zeros((0, 3), dtype=np.int64), np.asarray(F)


def test_build_faces_swaps_a_flat_face_and_keeps_the_shared_edge():
    X, Q, T, F = _grid_face()
    top = {tuple(p) for p in X[np.isclose(X[:, 1], 3.0 * 26)].tolist()}
    X2, Q2, T2, F2, info = SPB.build_faces(X, Q, T, F)
    assert [b["face"] for b in info["built"]] == [0], info
    assert len(F2) == len(Q2) + len(T2)
    # the neighbour's cells are untouched, and every node of the shared edge is still there, where it was
    assert int((F2 == 1).sum()) == int((F == 1).sum())
    assert top <= {tuple(p) for p in X2.tolist()}
    # the mesh is still one sheet: no edge with more than two cells, and the only free loops are the rim and the hole
    cnt: dict = {}
    for c in [*Q2.tolist(), *T2.tolist()]:
        for a, b in zip(c, c[1:] + c[:1]):
            cnt[frozenset((a, b))] = cnt.get(frozenset((a, b)), 0) + 1
    assert max(cnt.values()) == 2
    assert np.abs(X2[:, 2]).max() == 0.0
    # carry: a per-node array follows the nodes that stayed; new nodes take the fill
    flag = np.zeros(len(X), dtype=bool)
    from meshpipeline.engines.gmsh import shell_first_washer as SFW
    out = SFW.carry(flag, True, info)
    assert len(out) == len(X2) and out.any() and not out.all()


class _TwoFaces:
    """A made-up mid-surface for the grid face: the strip along the top is another face; everything is flat."""

    def faces_at(self, P):
        return (np.atleast_2d(P)[:, 1] > 3.0 * 26).astype(int)

    def project(self, P):
        return np.atleast_2d(np.asarray(P, dtype=float))


def test_rebuild_face_is_a_tool_the_ai_loop_can_call():
    from meshpipeline.engines import shell_ai_loop as L
    from meshpipeline.engines.gmsh import shell_region_tools as RT
    from meshpipeline.engines.shell_mesh import ShellMesh
    X, Q, T, F = _grid_face()
    n = len(Q)
    mesh = ShellMesh(xyz=X, quads=Q, trias=T, wall=np.ones(n), mid=["Mid_0" if f == 0 else "Mid_1" for f in F],
                     part=["Part_1"] * n)
    rim = int(np.argmin(np.linalg.norm(X - np.array([57.0, 36.0, 0.0]), axis=1)))     # (a corner of the hole)
    res = RT.apply_tool(mesh, _TwoFaces(), "rebuild_face", {"hole": [rim]})
    assert res.ok, res.note
    assert "built in sections" in res.note and res.touched
    assert list(res.mesh.mid).count("Mid_1") == int((F == 1).sum())
    top = {tuple(p) for p in X[np.isclose(X[:, 1], 3.0 * 26)].tolist()}
    assert top <= {tuple(p) for p in np.asarray(res.mesh.xyz).tolist()}
    # ... and it is on the model's menu as a whole-panel tool, with a line on when to reach for it
    menu = L.RegionToolBox().menu
    assert L.panel_tool("rebuild_face", menu["rebuild_face"]) and menu["rebuild_face"]["use_when"]
    assert "run" not in menu["rebuild_face"]
    # PLATE-9: a face bent one way (it unrolls flat) is built too, and so is the face an area lies on, no hole named
    bent = ShellMesh(xyz=np.column_stack([X[:, 0], X[:, 1], 0.004 * (X[:, 0] - 60.0) ** 2]), quads=Q, trias=T,
                     wall=np.ones(n), mid=list(mesh.mid), part=list(mesh.part))
    yes = RT.apply_tool(bent, _TwoFaces(), "rebuild_face", {"hole": [rim]})
    assert yes.ok and "curved face built in sections" in yes.note, yes.note
    z_new = np.asarray(yes.mesh.xyz)
    assert float(np.abs(z_new[:, 2] - 0.004 * (z_new[:, 0] - 60.0) ** 2).max()) < 0.5       # on the bent face
    by_area = RT.apply_tool(mesh, _TwoFaces(), "rebuild_face", {"region": [0, 1, 2]})
    assert by_area.ok and "built in sections" in by_area.note, by_area.note
    assert not RT.apply_tool(mesh, _TwoFaces(), "rebuild_face", {}).ok


def test_build_faces_leaves_a_curved_face_and_says_why():
    X, Q, T, F = _grid_face()
    X = X.copy()
    X[:, 2] = 0.02 * (X[:, 0] - 60.0) ** 2            # (bent into a trough: not flat)
    X2, Q2, T2, F2, info = SPB.build_faces(X, Q, T, F)
    assert not info["built"] and info["kept"] and "not flat" in info["kept"][0]["why"]
    assert np.array_equal(Q2, Q) and np.array_equal(X2, X)


def _bend(n_a: int = 14, n_l: int = 10, R: float = 20.0, L: float = 30.0):
    """A quarter of a tube (radius R, length L) as a grid of quads: a face that unrolls flat."""
    th = np.linspace(0.0, np.pi / 2, n_a + 1)
    zs = np.linspace(0.0, L, n_l + 1)
    X = np.array([[R * np.cos(a), R * np.sin(a), z] for z in zs for a in th])
    conn = [[j * (n_a + 1) + i, j * (n_a + 1) + i + 1, (j + 1) * (n_a + 1) + i + 1, (j + 1) * (n_a + 1) + i]
            for j in range(n_l) for i in range(n_a)]
    return X, conn


def _edges(conn):
    ee: dict = {}
    for e, c in enumerate(conn):
        for a, b in zip(c, c[1:] + c[:1], strict=True):
            ee.setdefault((min(a, b), max(a, b)), []).append(e)
    return ee


def test_a_bend_lays_flat_without_stretching():
    X, conn = _bend()
    uv, stretch = SPB.lay_flat(X, conn)
    assert 0.98 < stretch[0] <= stretch[1] < 1.02
    side = np.linalg.norm(uv[14] - uv[0])                  # the quarter arc, laid straight
    assert abs(side - 20.0 * np.pi / 2) < 0.4


def test_a_dome_is_refused_as_curved_two_ways():
    n = 12
    X = np.array([[20 * np.sin(p) * np.cos(t), 20 * np.sin(p) * np.sin(t), 20 * np.cos(p)]
                  for p in np.linspace(0.15, 1.45, n + 1) for t in np.linspace(0.0, 2.6, n + 1)])
    conn = [[j * (n + 1) + i, j * (n + 1) + i + 1, (j + 1) * (n + 1) + i + 1, (j + 1) * (n + 1) + i]
            for j in range(n) for i in range(n)]
    got = SPB.build_one(X, conn, list(range(len(conn))), _edges(conn), need_hole=False, flat_only=False)
    assert isinstance(got, str) and "curved two ways" in got


def test_a_curved_face_with_no_hole_is_built_as_rows_on_the_face():
    X, conn = _bend()
    reg = list(range(len(conn)))
    assert SPB.build_one(X, conn, reg, _edges(conn)) .startswith("not flat")          # the first-mesh step: as before
    got = SPB.build_one(X, conn, reg, _edges(conn), need_hole=False, flat_only=False, judge_triangles=False)
    assert not isinstance(got, str), got
    assert got["curved"] and not got["trias"] and abs(len(got["quads"]) - len(conn)) <= 0.25 * len(conn)
    r = np.hypot(got["new_pts"][:, 0], got["new_pts"][:, 1])
    assert len(r) and float(np.abs(r - 20.0).max()) < 0.06  # on the first mesh's cells: within their chord sag
    assert got["new_pts"][:, 2].min() > -1e-6 and got["new_pts"][:, 2].max() < 30.0 + 1e-6


def test_a_flat_face_with_no_hole_is_built_only_when_asked():
    xs = np.arange(9) * 2.0
    X = np.array([[x, y, 0.0] for y in xs for x in xs])
    conn = [[j * 9 + i, j * 9 + i + 1, (j + 1) * 9 + i + 1, (j + 1) * 9 + i] for j in range(8) for i in range(8)]
    reg = list(range(len(conn)))
    assert SPB.build_one(X, conn, reg, _edges(conn)) == "no hole found in it"
    got = SPB.build_one(X, conn, reg, _edges(conn), need_hole=False)
    assert not isinstance(got, str) and len(got["quads"]) == 64 and not got["trias"] and not got["curved"]
