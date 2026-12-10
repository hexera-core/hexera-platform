"""SHMESH-182: the region tools keep their contract - new mesh, frozen edge, never a raise."""
import math
import re

import numpy as np

from meshpipeline.engines.gmsh import shell_region_tools as RT
from meshpipeline.engines.shell_mesh import ShellMesh


def _plate(nx=10, ny=6, tri_block=((3, 7), (2, 5))):
    """A flat nx-by-ny plate of 1 mm quads; the cells in tri_block (i range, j range) cut into two triangles each."""
    xyz = np.asarray([(i, j, 0.0) for j in range(ny + 1) for i in range(nx + 1)], dtype=float)

    def n(i, j):
        return j * (nx + 1) + i

    quads, trias = [], []
    (i0, i1), (j0, j1) = tri_block
    for j in range(ny):
        for i in range(nx):
            q = [n(i, j), n(i + 1, j), n(i + 1, j + 1), n(i, j + 1)]
            if i0 <= i < i1 and j0 <= j < j1:
                trias += [[q[0], q[1], q[2]], [q[0], q[2], q[3]]]
            else:
                quads.append(q)
    k = len(quads) + len(trias)
    return ShellMesh(xyz=xyz, quads=np.asarray(quads), trias=np.asarray(trias), wall=np.full(k, 2.0),
                     mid=["Mid_1"] * k, part=["Part_1"] * k, groups={"all": np.arange(k)})


def test_rows_fill_a_triangle_patch_with_the_edge_frozen():
    mesh = _plate()
    tri_ids = list(range(len(mesh.quads), mesh.n_elements))
    loops = RT.region_boundary(mesh, tri_ids)
    assert len(loops) == 1 and len(loops[0].corners) == 4 and len(loops[0].nodes) == 14
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "remesh_rows", {"region": tri_ids})
    assert res.ok and res.frozen_ok, res.note
    assert res.before == {"quads": 48, "trias": 24} and res.after == {"quads": 60, "trias": 0}
    assert res.on_cad_gap_mm == 0.0 and len(res.touched) == 12
    assert len(mesh.trias) == 24                     # (the input is never changed)
    assert len(res.mesh.groups["all"]) == 60
    N = [np.cross(*(res.mesh.xyz[q[1:3]] - res.mesh.xyz[q[0]]))[2] for q in res.mesh.quads]
    assert min(N) > 0                                # (every quad turned the same way)


def test_a_box_pick_follows_the_surface_and_grow_adds_a_layer():
    mesh = _plate()
    reg = RT.region_from_box(mesh, (5.0, 3.5, 0.0), (1, 0, 0), 1.9, 0.9)
    C = np.asarray([mesh.xyz[c].mean(axis=0) for c in RT._conn(mesh)])
    assert reg.elements and all(abs(C[e][0] - 5) <= 1.9 and abs(C[e][1] - 3.5) <= 0.9 for e in reg.elements)
    assert len(RT.grow(mesh, reg, 1).elements) > len(reg.elements)


def test_rows_refuse_a_region_with_a_hole_and_unequal_sides():
    mesh = _plate(tri_block=((0, 0), (0, 0)))
    ring = [e for e in range(mesh.n_elements) if e not in (24, 25)]
    res = RT.apply_tool(mesh, None, "remesh_rows", {"region": RT.region_from_elements(ring)})
    assert not res.ok and res.mesh is mesh and "loops" in res.note


def test_smooth_moves_only_inside_nodes():
    mesh = _plate(tri_block=((0, 0), (0, 0)))
    mesh.xyz[3 * 11 + 5] += (0.4, 0.3, 0.0)
    reg = RT.region_from_box(mesh, (5.0, 3.0, 0.0), (1, 0, 0), 1.9, 1.9)
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "smooth", {"region": reg, "iterations": 10})
    assert res.ok and res.frozen_ok
    assert np.linalg.norm(res.mesh.xyz[3 * 11 + 5] - (5, 3, 0)) < 0.05


def test_every_tool_is_listed_and_nothing_raises():
    mesh = _plate()
    for name, spec in RT.REGION_TOOLS.items():
        assert spec["description"] and isinstance(spec["args"], dict)
        res = RT.apply_tool(mesh, None, name, {"region": [0, 1], "hole": "junk", "p0_xyz": None})
        assert res.mesh is mesh or res.ok
    assert not RT.apply_tool(mesh, None, "no_such_tool", {}).ok
    a, b = RT.split_region(mesh, list(range(mesh.n_elements)), (5, 0, 0), (5, 6, 0))
    assert a.elements and b.elements and not (a.elements & b.elements)


def _holed_plate(nx=12, ny=12, hole=((5, 7), (5, 7)), knotty=False):
    """A plate of 1 mm quads with a square hole; knotty: the cells within 2 of the hole cut into triangles (the
    clean grid round a square hole is already the rings: nothing to do there)."""
    (i0, i1), (j0, j1) = hole
    m = _plate(nx, ny, tri_block=((i0 - 2, i1 + 2), (j0 - 2, j1 + 2)) if knotty else ((0, 0), (0, 0)))

    def out(c):
        x, y = m.xyz[c].mean(axis=0)[:2]
        return not (i0 < x < i1 and j0 < y < j1)
    Q = np.asarray([q for q in m.quads if out(q)], dtype=np.int64)
    T = np.asarray([t for t in m.trias if out(t)], dtype=np.int64).reshape(-1, 3)
    k = len(Q) + len(T)
    return ShellMesh(xyz=m.xyz, quads=Q, trias=T, wall=np.full(k, 2.0), mid=["Mid_1"] * k, part=["Part_1"] * k)


def test_free_refill_of_an_l_shaped_area_keeps_its_edge():
    mesh = _plate(tri_block=((2, 7), (1, 5)))
    tri_ids = list(range(len(mesh.quads), mesh.n_elements))
    C = np.asarray([mesh.xyz[c].mean(axis=0) for c in RT._conn(mesh)])
    ell = [e for e in tri_ids if not (C[e][0] > 4.5 and C[e][1] > 3.0)]
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "remesh_free", {"region": ell})
    assert res.ok and res.frozen_ok, res.note
    assert res.on_cad_gap_mm < 1e-9 and res.after["trias"] < res.before["trias"]
    for q in res.mesh.quads:
        assert np.cross(*(res.mesh.xyz[q[1:3]] - res.mesh.xyz[q[0]]))[2] > 0


def test_hole_rings_round_a_square_hole():
    # (round a square hole in a clean grid the rings already stand: nothing gets worse, nothing changes)
    clean = _holed_plate()
    rim = [int(np.argmin(np.linalg.norm(clean.xyz - (5.0, 5.0, 0.0), axis=1)))]
    for extra in ({}, {"zone": False}, {"o_grid": False}):
        res = RT.apply_tool(clean, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                            {"hole": rim, "rings": 2} | extra)
        assert not res.ok and res.mesh is clean and "nothing changed" in res.note, (extra, res.note)
    mesh = _holed_plate(knotty=True)
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings", {"hole": rim, "rings": 2})
    assert res.ok and res.frozen_ok, res.note
    assert "hole zone" in res.note and res.after["trias"] == 0, res.note      # (the structured zone first)
    box = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                        {"hole": rim, "rings": 2, "zone": False})
    assert box.ok and "box-in-box" in box.note and box.after["trias"] == 0, box.note
    old = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                        {"hole": rim, "rings": 2, "o_grid": False})
    assert old.ok and "2 full rings of 8 quads" in old.note, old.note
    few = RT.apply_tool(mesh, None, "set_hole_rings", {"hole": rim, "rings": 6, "ring_width_mm": 3.0,
                                                        "allow_more_past": True})
    assert few.ok and "of the 6 rings asked fitted" in few.note     # (fewer, narrower rings: said)


class _SplitAt3(RT.PlaneSurface):
    def faces_at(self, P):
        return (np.atleast_2d(P)[:, 0] > 3.0).astype(np.int64) + 1


def test_rings_squeeze_up_to_a_feature_line_and_go_round_another_hole():
    mesh = _holed_plate(nx=16, ny=12, knotty=True)
    rim = [int(np.argmin(np.linalg.norm(mesh.xyz - (5.0, 5.0, 0.0), axis=1)))]
    res = RT.apply_tool(mesh, _SplitAt3((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                        {"hole": rim, "rings": 2, "o_grid": False})
    assert res.ok and res.frozen_ok, res.note
    assert "2 full rings" in res.note and "squeezed" in res.note, res.note
    # (a second hole two cells to the right: inside the ring area, kept as a hole, rings squeezed towards it)
    m = mesh

    def out(c):
        x, y = m.xyz[c].mean(axis=0)[:2]
        return not (9 < x < 10 and 5 < y < 7)
    Q = np.asarray([q for q in m.quads if out(q)], dtype=np.int64)
    T = np.asarray([t for t in m.trias if out(t)], dtype=np.int64).reshape(-1, 3)
    k = len(Q) + len(T)
    two = ShellMesh(xyz=m.xyz, quads=Q, trias=T, wall=np.full(k, 2.0), mid=["Mid_1"] * k, part=["Part_1"] * k)
    r2 = RT.apply_tool(two, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                       {"hole": rim, "rings": 2, "zone": False})
    assert r2.ok and r2.frozen_ok, r2.note
    assert "other hole" in r2.note, r2.note
    assert len(RT._loops(RT._conn(r2.mesh), frozenset(range(r2.mesh.n_elements)))) == 3     # (outer edge + 2 holes)


class _TwoFaces(RT.PlaneSurface):
    """A flat plate whose mid-surface is two faces, split at x = 5 (a feature line)."""

    def faces_at(self, P):
        return (np.atleast_2d(P)[:, 0] > 5.0).astype(np.int64) + 1


def test_a_refill_stays_on_one_face_unless_told_and_the_gap_is_measured_between_nodes():
    mesh = _plate()
    tri_ids = list(range(len(mesh.quads), mesh.n_elements))      # (cells x 3..7: across the line at x = 5)
    cad = _TwoFaces((0, 0, 0), (0, 0, 1))
    res = RT.apply_tool(mesh, cad, "remesh_free", {"region": tri_ids})
    assert res.ok and "kept to one mid-surface face" in res.note
    C = np.asarray([res.mesh.xyz[c].mean(axis=0) for c in RT._conn(res.mesh)])
    assert all(C[e][0] < 5.0 for e in res.touched) or all(C[e][0] > 5.0 for e in res.touched)
    both = RT.apply_tool(mesh, cad, "remesh_free", {"region": tri_ids, "cross_features": True})
    assert both.ok and "kept to one" not in both.note
    rows = RT.apply_tool(mesh, cad, "remesh_rows", {"region": tri_ids, "cross_features": True})
    assert rows.ok and rows.frozen_ok and "two faces redone together" in rows.note, rows.note
    assert rows.after["trias"] == 0, rows.note
    for e in rows.touched:                           # (no new element runs across the feature line at x = 5)
        x = rows.mesh.xyz[RT._conn(rows.mesh)[e]][:, 0]
        assert x.max() <= 5.0 + 1e-9 or x.min() >= 5.0 - 1e-9
    assert res.on_cad_gap_mm < 1e-9



def test_a_four_sided_area_grows_to_the_feature_line_and_rows_fill_it():
    mesh = _plate()
    q = len(mesh.quads)
    flat = RT.PlaneSurface((0, 0, 0), (0, 0, 1))
    got = RT.four_sided_area(mesh, flat, seed_element=q + 3)          # (a triangle in the middle of the patch)
    assert not isinstance(got, str), got
    reg, corners = got
    assert len(reg.elements) == mesh.n_elements and sorted(got.counts) == [6, 6, 10, 10]
    assert all(s == "the mesh edge" for s in got.stops)
    res = RT.apply_tool(mesh, flat, "remesh_rows", {"region": reg, "corners": corners})
    assert res.ok and res.frozen_ok and res.after == {"quads": 60, "trias": 0}, res.note
    two = RT.four_sided_area(mesh, _TwoFaces((0, 0, 0), (0, 0, 1)), seed_element=q + 3)
    C = np.asarray([mesh.xyz[c].mean(axis=0) for c in RT._conn(mesh)])
    assert all(C[e][0] < 5 for e in two.region.elements) and "a feature line" in two.stops
    small = RT.four_sided_area(mesh, flat, pick=list(range(mesh.n_elements)), size_mm=3.0)
    assert max(small.counts) <= 4 and small.left_out > 0
    assert isinstance(RT.four_sided_area(mesh, flat, seed_element=10 ** 6), str)


def test_rows_with_one_pair_of_sides_unequal_put_the_difference_in_one_row():
    mesh = _plate(nx=8, ny=6, tri_block=((0, 0), (0, 0)))
    # (the bottom row of a 4 x 4 block cut finer: its bottom edge gets 4 extra nodes)
    X = list(mesh.xyz)
    quads = [list(q) for q in mesh.quads]
    C = np.asarray([mesh.xyz[q].mean(axis=0) for q in mesh.quads])
    blk = [e for e in range(len(quads)) if 2 < C[e][0] < 6 and 1 < C[e][1] < 5]
    keep = [q for e, q in enumerate(quads) if e not in blk]
    below = [e for e in range(len(quads)) if 2 < C[e][0] < 6 and 0 < C[e][1] < 1]
    newq = []
    for e in below:
        a, b, c, d = quads[e]
        m1 = len(X)
        X.append((mesh.xyz[a] + mesh.xyz[b]) / 2)
        m2 = len(X)
        X.append((mesh.xyz[d] + mesh.xyz[c]) / 2)
        newq += [[a, m1, m2, d], [m1, b, c, m2]]
    keep = [q for q in keep if q not in [quads[e] for e in below]] + newq
    # (the block as triangles fanned from its rows, its bottom edge on the finer nodes)
    xyz = np.asarray(X, dtype=float)
    blkq = [quads[e] for e in blk]
    tris = []
    for a, b, c, d in blkq:
        tris += [[a, b, c], [a, c, d]]
    # (split the triangles touching the fine edge so the block's edge matches the fine nodes)
    fine = {tuple(sorted((q[0], q[3]))) for q in newq} | {tuple(sorted((q[1], q[2]))) for q in newq}
    out = []
    for t in tris:
        done = False
        for k in range(3):
            u, w = t[k], t[(k + 1) % 3]
            mid = [i for i in range(len(X)) if i >= len(mesh.xyz) and np.allclose(xyz[i], (xyz[u] + xyz[w]) / 2)]
            if mid:
                o = t[(k + 2) % 3]
                out += [[u, mid[0], o], [mid[0], w, o]]
                done = True
                break
        if not done:
            out.append(t)
    assert fine
    k = len(keep) + len(out)
    m = ShellMesh(xyz=xyz, quads=np.asarray(keep), trias=np.asarray(out), wall=np.full(k, 2.0), mid=["M"] * k,
                  part=["P"] * k)
    ids = list(range(len(keep), k))
    res = RT.apply_tool(m, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "remesh_rows", {"region": ids})
    assert res.ok and res.frozen_ok, res.note
    assert "next to the 8-element side" in res.note and "2:1" in res.note
    assert res.after["trias"] == 0                   # (an even edge count: all quads, a 2:1 template row)


def test_elements_running_either_way_round_are_handled_and_kept_as_they_came():
    mesh = _plate()
    q = len(mesh.quads)
    mesh.trias = mesh.trias[:, [0, 2, 1]].copy()                     # (the patch runs the other way round)
    mesh.quads[[0, 5]] = mesh.quads[[0, 5]][:, [0, 3, 2, 1]]         # (and two quads far from it)
    tri_ids = list(range(q, mesh.n_elements))
    loops = RT.region_boundary(mesh, tri_ids)
    assert len(loops) == 1 and len(loops[0].corners) == 4
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "remesh_rows", {"region": tri_ids})
    assert res.ok and res.frozen_ok and res.after == {"quads": 60, "trias": 0}, res.note
    assert [list(x) for x in res.mesh.quads[[0, 5]]] == [list(x) for x in mesh.quads[[0, 5]]]   # (kept as they came)
    N = [np.cross(*(res.mesh.xyz[x[1:3]] - res.mesh.xyz[x[0]]))[2] for x in res.mesh.quads[res.touched]]
    assert min(N) > 0 or max(N) < 0                  # (the new quads all one way)


def _block(a, b, nv, W=12.0, H=3.0, below=0):
    """A W x H rectangle cut into triangles (Delaunay) with a nodes along the bottom, b along the top and nv along
    each side; `below` rows of plain quads under it (a across). Returns (mesh, the rectangle's element ids)."""
    from scipy.spatial import Delaunay
    pts = ([(W * i / a, 0.0) for i in range(a + 1)] + [(W * i / b, H) for i in range(b + 1)]
           + [(0.0, H * j / nv) for j in range(1, nv)] + [(W, H * j / nv) for j in range(1, nv)])
    xy = np.asarray(pts)
    tri = Delaunay(xy).simplices.tolist()
    xyz = [(x, y, 0.0) for x, y in xy]
    quads = []
    for r in range(below):
        y = -(r + 1) * 1.0
        base = len(xyz)
        xyz += [(W * i / a, y, 0.0) for i in range(a + 1)]
        top = list(range(a + 1)) if r == 0 else list(range(base - a - 1, base))
        quads += [[base + i, base + i + 1, top[i + 1], top[i]] for i in range(a)]
    k = len(quads) + len(tri)
    m = ShellMesh(xyz=np.asarray(xyz, dtype=float), quads=np.asarray(quads, dtype=np.int64).reshape(-1, 4),
                  trias=np.asarray(tri, dtype=np.int64), wall=np.full(k, 1.0), mid=["M"] * k, part=["P"] * k)
    return m, list(range(len(quads), k))


def test_template_rows_take_a_count_change_with_quads_only_unless_the_edge_count_is_odd():
    flat = RT.PlaneSurface((0, 0, 0), (0, 0, 1))
    for a, b, nv, trias in ((12, 4, 2, 0), (12, 4, 1, 0), (10, 6, 3, 0), (9, 4, 2, 1), (20, 4, 2, 0)):
        mesh, ids = _block(a, b, nv)
        res = RT.apply_tool(mesh, flat, "remesh_rows", {"region": ids})
        # (an ok result never leaves more elements past Nastran's limits; a flat one-row 3:1 change cannot hold them)
        assert res.ok or "Nastran" in res.note, (a, b, nv, res.note)
        assert not res.ok or res.limits_after["past"] <= res.limits_before["past"], (a, b, nv, res.note)
        if not res.ok:
            res = RT.apply_tool(mesh, flat, "remesh_rows", {"region": ids, "allow_more_past": True})
        assert res.ok and res.frozen_ok, (a, b, nv, res.note)
        assert res.after["trias"] == trias, (a, b, nv, res.note)
        assert "template" in res.note, res.note
        for q in res.mesh.quads:                     # (no fold: every quad turns the same way, convex enough)
            P = res.mesh.xyz[q]
            assert RT._min_jac(P, np.array([0, 0, 1.0])) > 0.05 or RT._min_jac(P, np.array([0, 0, -1.0])) > 0.05


class _Band(RT.PlaneSurface):
    """A flat plate whose mid-surface faces are split at y = 0 (a feature line): face 2 above, face 1 below."""

    def faces_at(self, P):
        return (np.atleast_2d(P)[:, 1] > 0.0).astype(np.int64) + 1


def test_strip_rows_lay_a_whole_strip_with_very_different_long_sides_as_plain_rows():
    mesh, ids = _block(12, 3, 2, W=24.0, H=2.0, below=2)           # (a 24 x 2 strip: 12 nodes on one side, 3 on the other)
    cad = _Band((0, 0, 0), (0, 0, 1))
    res = RT.apply_tool(mesh, cad, "strip_rows", {"point_xyz": [12.0, 1.0, 0.0]})
    assert res.ok and res.frozen_ok, res.note
    assert res.regions and set(res.regions[0].elements) == set(ids)
    assert res.after["trias"] == 0 and "resplit" in res.note, res.note
    # (without leave to resplit, 12 -> 3 over two flat rows: the template cells would break Nastran's limits, so the
    # tool refuses unless the caller allows it)
    fixed = RT.apply_tool(mesh, cad, "strip_rows", {"region": ids, "may_resplit_side": None})
    assert not fixed.ok and "Nastran" in fixed.note and fixed.limits_after["past"] > 0, fixed.note
    let = RT.apply_tool(mesh, cad, "strip_rows", {"region": ids, "may_resplit_side": None, "allow_more_past": True})
    assert let.ok and let.after["trias"] <= 1 and "template" in let.note, let.note


def test_resplit_one_side_makes_plain_rows_and_relays_the_row_beyond():
    flat = RT.PlaneSurface((0, 0, 0), (0, 0, 1))
    mesh, ids = _block(12, 4, 2, below=2)
    anyr = RT.apply_tool(mesh, flat, "remesh_rows", {"region": ids, "may_resplit_side": "any"})
    assert anyr.ok and anyr.frozen_ok and anyr.after["trias"] == 0, anyr.note     # (its choice: the free top edge)
    # (the row beyond relaid 12 -> 4 in one row would put a 3:1 cell's top quad at Nastran's taper limit: of the side
    # changes tried, each judged after the mend, one that holds the limits is taken - 12 -> 6, the template row in the
    # area next to the old side)
    res = RT.apply_tool(mesh, flat, "remesh_rows", {"region": ids, "may_resplit_side": [6.0, 0.0, 0.0]})
    assert res.ok and res.frozen_ok, res.note
    assert "side 0 resplit 12 -> " in res.note and "row beyond" in res.note, res.note
    assert res.after["trias"] == 0 and res.limits_after["past"] <= res.limits_before["past"], res.note
    # (relay_rows=2: the change may spread over the two rows below)
    two = RT.apply_tool(mesh, flat, "remesh_rows", {"region": ids, "may_resplit_side": [6.0, 0.0, 0.0],
                                                    "relay_rows": 2})
    assert two.ok and two.frozen_ok and "the 2 rows beyond it" in two.note, two.note
    assert two.after["trias"] == 0 and two.limits_after["past"] <= two.limits_before["past"], two.note
    odd, ids = _block(5, 4, 2)                       # (an odd edge count and a free bottom edge: 5 -> 4, plain rows)
    r2 = RT.apply_tool(odd, flat, "remesh_rows", {"region": ids, "may_resplit_side": "any"})
    assert r2.ok and r2.frozen_ok and r2.after == {"quads": 8, "trias": 0}, r2.note
    no = RT.apply_tool(odd, flat, "remesh_rows", {"region": ids})
    assert no.ok and no.after["trias"] == 1           # (without leave to resplit, the odd count forces one)


def test_a_region_of_two_pieces_is_redone_piece_by_piece_and_a_collapsed_flat_map_never_reaches_gmsh():
    # (two triangle blocks of one plate that meet at one node only: one flat map would lay them as two points)
    mesh = _plate(nx=8, ny=4, tri_block=((0, 0), (0, 0)))
    q = np.asarray([mesh.xyz[c].mean(axis=0) for c in mesh.quads])
    first = [i for i in range(len(q)) if q[i][0] < 2 and q[i][1] < 2]
    second = [i for i in range(len(q)) if 2 < q[i][0] < 4 and 2 < q[i][1] < 4]
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "remesh_free", {"region": first + second})
    assert res.ok and "2 pieces" in res.note, res.note
    assert res.limits_after["past"] <= res.limits_before["past"]
    flat = [[(0, (0.0, 0.0)), (1, (1.0, 0.0)), (2, (2.0, 0.0))]]
    assert "collapsed" in RT._flat_bad(flat)
    assert "crosses" in RT._flat_bad([[(0, (0.0, 0.0)), (1, (3.0, 1.0)), (2, (3.0, 0.0)), (3, (0.0, 2.0))]])
    assert RT._flat_bad([[(0, (0.0, 0.0)), (1, (1.0, 0.0)), (2, (1.0, 1.0)), (3, (0.0, 1.0))]]) == ""


class _Cylinder:
    """A cylinder of radius R round the y axis: the mid-surface of a bent plate."""

    def __init__(self, R):
        self.R = R

    def project(self, P):
        P = np.atleast_2d(np.asarray(P, dtype=float))
        r = np.hypot(P[:, 0], P[:, 2])
        out = P.copy()
        out[:, 0] *= self.R / r
        out[:, 2] *= self.R / r
        return out

    def faces_at(self, P):
        return np.ones(len(np.atleast_2d(P)), dtype=np.int64)


def test_a_result_standing_further_off_the_surface_than_the_old_elements_is_never_ok(monkeypatch):
    R, n = 5.0, 8
    xyz = np.asarray([(R * np.sin(i / R), j, R * np.cos(i / R)) for j in range(5) for i in range(n + 1)])

    def v(i, j):
        return j * (n + 1) + i
    quads = [[v(i, j), v(i + 1, j), v(i + 1, j + 1), v(i, j + 1)] for j in range(4) for i in range(n)]
    k = len(quads)
    mesh = ShellMesh(xyz=xyz, quads=np.asarray(quads, dtype=np.int64), trias=np.zeros((0, 3), dtype=np.int64),
                     wall=np.full(k, 1.0), mid=["M"] * k, part=["P"] * k)
    block = [j * n + i for j in (1, 2) for i in (3, 4)]          # (2 x 2 quads, 2 mm across a 5 mm radius)

    def merge(m, cad, args):                                     # (one big quad over the four: its middle sags)
        out, new, remap = RT._rebuild(m, frozenset(block), np.zeros((0, 3)), [[v(3, 1), v(5, 1), v(5, 3), v(3, 3)]], [])
        return RT.ToolResult(True, out, touched=new, note="merged")
    monkeypatch.setitem(RT.REGION_TOOLS, "_merge", {"description": "", "args": {"region": {}}, "run": merge})
    res = RT.apply_tool(mesh, _Cylinder(R), "_merge", {"region": block})
    assert not res.ok and "old ones stood" in res.note, res.note
    assert res.mesh is mesh


def test_hole_rings_build_an_o_grid_box_round_the_hole_when_the_box_is_clean():
    mesh = _holed_plate(nx=10, ny=10, hole=((4, 6), (4, 6)), knotty=True)
    rim = [int(i) for i in range(len(mesh.xyz)) if max(abs(mesh.xyz[i][0] - 5), abs(mesh.xyz[i][1] - 5)) == 1]
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                        {"hole": rim, "rings": 2, "zone": False})
    assert res.ok and res.frozen_ok and "box-in-box" in res.note and "0 triangles in the block" in res.note, res.note
    assert res.after["trias"] == 0 and res.limits_after["past"] <= res.limits_before["past"], res.note


def _round_hole_plate(fan_rows=False):
    """A 12 x 12 plate of 1 mm quads with a round hole (16 rim nodes, r 1.3 mm) at (6, 6): the cells within 1.9 mm
    of it gone, the gap round the hole filled with triangles (a knotty patch). fan_rows: the plate bent into a fan
    (rows curving, as on a flange), so no straight box in the flat map follows them."""
    from matplotlib.path import Path as MP
    from scipy.spatial import Delaunay
    mp = _plate(12, 12, tri_block=((0, 0), (0, 0)))
    X = mp.xyz.copy()
    cq = np.asarray([X[q].mean(axis=0) for q in mp.quads])
    keep = [i for i in range(len(mp.quads)) if np.linalg.norm(cq[i][:2] - (6, 6)) > 1.9]
    used = sorted({v for i in keep for v in mp.quads[i]})
    ring = np.asarray([(6 + 1.3 * np.cos(a), 6 + 1.3 * np.sin(a), 0.0)
                       for a in np.linspace(0, 2 * np.pi, 16, endpoint=False)])
    Q = mp.quads[keep]
    bnd = [v for v in used if np.linalg.norm(X[v][:2] - (6, 6)) < 2.95]
    pts = np.vstack([X[bnd][:, :2], ring[:, :2]])
    polys = [X[q][:, :2] for q in Q]
    ok = []
    for t in Delaunay(pts).simplices:
        cc = pts[t].mean(axis=0)
        if np.linalg.norm(cc - (6, 6)) < 1.3 or any(
                MP(p).contains_point(cc) for p in polys if np.linalg.norm(p.mean(axis=0) - cc) < 1.5):
            continue
        ok.append(t)
    nid = dict(enumerate(bnd)) | {len(bnd) + i: len(X) + i for i in range(len(ring))}
    xyz = np.vstack([X, ring])
    if fan_rows:
        # (x -> angle, y -> radius: the rows of constant y become arcs round a far centre)
        r, a = 30.0 + xyz[:, 1], (xyz[:, 0] - 6.0) / 36.0
        xyz = np.column_stack([r * np.sin(a), r * np.cos(a), np.zeros(len(xyz))])
    T = np.asarray([[nid[int(a_)] for a_ in t] for t in ok])
    k = len(Q) + len(T)
    return ShellMesh(xyz=xyz, quads=Q, trias=T, wall=np.full(k, 1.0), mid=["M"] * k, part=["P"] * k), len(X)


def test_hole_zone_lays_one_o_grid_from_the_rim_out_to_a_loop_of_the_panels_rows():
    for fan in (False, True):
        mesh, r0 = _round_hole_plate(fan_rows=fan)
        res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                            {"hole": [r0], "rings": 2})
        assert res.ok and res.frozen_ok and "hole zone" in res.note, res.note
        assert res.after["trias"] == 0 and "2 ring(s)" in res.note, res.note
        assert res.limits_after["past"] <= res.limits_before["past"], res.note
        # (the rim's count comes from the hole - 8.2 mm round, 1 mm elements - or from the box of the panel's rows it
        # sits in (6 x 6, as a hand-made mesh would), never from a far loop)
        rim_n = int(re.search(r"rim laid again with (\d+) divisions", res.note).group(1))
        assert 12 <= rim_n <= 24, res.note
        conn = RT._conn(res.mesh)
        ne = RT._node_elems(conn)
        tch = set(res.touched)
        cz = mesh.xyz[r0:].mean(axis=0)
        loops = sorted(RT._loops(conn, frozenset(tch)),
                       key=lambda lp: float(np.mean(np.linalg.norm(res.mesh.xyz[lp] - cz, axis=1))))
        hole, edge = set(loops[0]), loops[-1]
        # (the two rings round the hole: all quads, no knot - any count change lies further out, next to the loop)
        r1 = {e for e in tch if set(conn[e]) & hole}
        n1 = {v for e in r1 for v in conn[e]} - hole
        r2 = {e for e in tch if set(conn[e]) & n1} - r1
        n2 = {v for e in r2 for v in conn[e]} - hole - set(edge)
        assert all(len(conn[e]) == 4 for e in r1 | r2), res.note
        assert all(len(ne[v]) == 4 for v in n1 | n2 if v not in edge), res.note
        if "one O-grid" in res.note:
            assert RT._zone_knots(res.mesh, res.touched) == 0, res.note
            # (every node on the zone's edge, but the four corners, keeps four elements round it: the rows run on)
            assert sum(1 for v in edge if len(ne[v]) != 4) == 4, res.note
        # (and the area round the hole ends far cleaner than the triangle patch it replaced)
        c, R = mesh.xyz[r0:].mean(axis=0), 4.5
        assert RT._area_flaws(res.mesh, c, R) < 0.5 * RT._area_flaws(mesh, c, R), res.note


def test_a_rim_laid_again_keeps_the_corners_of_a_square_hole_and_a_slot():
    # (a square hole, 4 nodes a side, its zone corners aimed at the middles of its sides: the hole's own corners
    # still each get a node)
    sq = [(-2 + i, -2) for i in range(4)] + [(2, -2 + i) for i in range(4)] + \
         [(2 - i, 2) for i in range(4)] + [(-2, 2 - i) for i in range(4)]
    U = np.asarray(sq, dtype=float)
    aims = [np.asarray(a, dtype=float) for a in ((0, -5), (5, 0), (0, 5), (-5, 0))]
    A = RT._rim_cut(U, np.zeros(2), aims, [3, 3, 3, 3])
    assert A is not None and len(A) == 12
    for corner in ((2, -2), (2, 2), (-2, 2), (-2, -2)):
        assert np.min(np.linalg.norm(A - corner, axis=1)) < 1e-9, corner
    # (a slot: two straight sides and two round ends; the new rim stays on it, round the ends too)
    ends = [(3 + 1.0 * np.cos(a), 1.0 * np.sin(a)) for a in np.linspace(-np.pi / 2, np.pi / 2, 7)]
    U = np.asarray(ends + [(-x, -y) for x, y in ends], dtype=float)
    aims = [np.asarray(a, dtype=float) for a in ((5, -5), (5, 5), (-5, 5), (-5, -5))]
    A = RT._rim_cut(U, np.zeros(2), aims, [4, 6, 4, 6])
    assert A is not None and len(A) == 20
    on = np.minimum(np.abs(np.abs(A[:, 1]) - 1.0) + (np.abs(A[:, 0]) > 3.0 + 1e-9),
                    np.abs(np.hypot(np.abs(A[:, 0]) - 3.0, A[:, 1]) - 1.0) + (np.abs(A[:, 0]) < 3.0 - 1e-9))
    assert float(on.max()) < 0.05                  # (on the rim's own chords: 0.034 off the true arc at most)


class _SplitAt5(RT.PlaneSurface):
    def faces_at(self, P):
        return (np.atleast_2d(P)[:, 0] > 5.0).astype(np.int64) + 1


def test_a_hole_where_two_faces_meet_keeps_its_rim_whole():
    mesh = _holed_plate(knotty=True)
    rim = [int(np.argmin(np.linalg.norm(mesh.xyz - (5.0, 5.0, 0.0), axis=1)))]
    res = RT.apply_tool(mesh, _SplitAt5((0, 0, 0), (0, 0, 1)), "set_hole_rings", {"hole": rim, "rings": 2})
    assert res.ok and res.frozen_ok, res.note
    assert "not a whole loop" not in res.note


class _TwoFacesLine(_TwoFaces):
    """_TwoFaces with its feature line: the line x = 5."""

    def to_line(self, P, fa, fb):
        Q = np.atleast_2d(np.asarray(P, dtype=float)).copy()
        Q[:, 0] = 5.0
        return Q


def _ragged(nx=10, ny=6):
    """An nx x ny mm plate of triangles whose inside nodes sit half a cell off the line x = 5 (a ragged staircase
    between the two faces' elements, as a mesh that did not follow the line has it)."""
    from scipy.spatial import Delaunay
    rng = np.random.default_rng(3)
    pts = ([(float(i), 0.0) for i in range(nx + 1)] + [(float(i), float(ny)) for i in range(nx + 1)]
           + [(0.0, float(j)) for j in range(1, ny)] + [(float(nx), float(j)) for j in range(1, ny)]
           + [(i + 0.5, j + 0.15 * rng.standard_normal()) for i in range(nx) for j in range(1, ny)])
    xy = np.asarray(pts)
    tri = Delaunay(xy).simplices
    k = len(tri)
    return ShellMesh(xyz=np.column_stack([xy, np.zeros(len(xy))]), quads=np.zeros((0, 4), dtype=np.int64),
                     trias=np.asarray(tri, dtype=np.int64), wall=np.full(k, 1.0), mid=["M"] * k, part=["P"] * k)


def test_junction_rows_lay_the_line_again_and_rows_run_straight_through_it():
    mesh = _ragged()
    cad = _TwoFacesLine((0, 0, 0), (0, 0, 1))
    ids = list(range(mesh.n_elements))
    res = RT.apply_tool(mesh, cad, "junction_rows", {"region": ids})
    assert res.ok and res.frozen_ok, res.note
    assert "line between them laid as one mesh line of 6 elements on the CAD line" in res.note, res.note
    assert res.after == {"quads": 60, "trias": 0}, res.note
    X = res.mesh.xyz
    on = [v for v in range(len(X)) if abs(X[v][0] - 5.0) < 1e-9]
    assert len(on) == 7, len(on)                        # (the line: its two frozen ends and 5 new nodes on it)
    for c in RT._conn(res.mesh):                        # (no element runs across the line)
        assert X[c][:, 0].max() <= 5.0 + 1e-9 or X[c][:, 0].min() >= 5.0 - 1e-9
    # (remesh_rows with cross_features does the same: both faces together first)
    rows = RT.apply_tool(mesh, cad, "remesh_rows", {"region": ids, "cross_features": True})
    assert rows.ok and "two faces redone together" in rows.note, rows.note
    one = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "junction_rows", {"region": ids})
    assert not one.ok and one.mesh is mesh and "one mid-surface face" in one.note


def test_junction_rows_keep_a_hole_inside_and_fill_its_side_round_it():
    mesh = _ragged(nx=12, ny=8)
    X, conn = mesh.xyz, RT._conn(mesh)
    hub = int(np.argmin(np.linalg.norm(X[:, :2] - np.asarray([9.0, 4.0]), axis=1)))
    keep = [e for e in range(mesh.n_elements) if hub not in conn[e]]       # (a hole round one node on the right)
    cad = _TwoFacesLine((0, 0, 0), (0, 0, 1))
    res = RT.apply_tool(mesh, cad, "junction_rows", {"region": keep})
    assert res.ok and res.frozen_ok, res.note
    assert "hole(s) kept as they are" in res.note and "laid as one mesh line" in res.note, res.note


def test_junction_rows_resplit_a_far_side_to_the_lines_count_and_relay_the_row_beyond():
    from scipy.spatial import Delaunay
    rng = np.random.default_rng(4)
    right = [0.0, 1.5, 3.0, 4.5, 6.0]                    # (the far side on face 2: 4 edges against the line's 6)
    pts = ([(float(i), 0.0) for i in range(11)] + [(float(i), 6.0) for i in range(11)]
           + [(0.0, float(j)) for j in range(1, 6)] + [(10.0, y) for y in right[1:-1]]
           + [(i + 0.5, j + 0.15 * rng.standard_normal()) for i in range(10) for j in range(1, 6)])
    xy = np.asarray(pts)
    tri = Delaunay(xy).simplices.tolist()
    xyz = [(x, y, 0.0) for x, y in xy]
    at = {(round(x, 6), round(y, 6)): i for i, (x, y) in enumerate(xy)}
    base = len(xyz)
    xyz += [(11.5, y, 0.0) for y in right] + [(13.0, y, 0.0) for y in right]     # (two plain rows beyond it)
    quads = ([[at[(10.0, right[k])], base + k, base + k + 1, at[(10.0, right[k + 1])]] for k in range(4)]
             + [[base + k, base + 5 + k, base + 6 + k, base + k + 1] for k in range(4)])
    k = len(quads) + len(tri)
    mesh = ShellMesh(xyz=np.asarray(xyz), quads=np.asarray(quads, dtype=np.int64), trias=np.asarray(tri, dtype=np.int64),
                     wall=np.full(k, 1.0), mid=["M"] * k, part=["P"] * k)
    cad = _TwoFacesLine((0, 0, 0), (0, 0, 1))
    ids = list(range(len(quads), k))
    res = RT.apply_tool(mesh, cad, "junction_rows", {"region": ids, "relay_rows": 2})
    assert res.ok and res.frozen_ok, res.note
    assert "far side resplit 4 -> 6" in res.note and "the 2 rows beyond it relaid" in res.note and res.after["trias"] == 0, res.note
    assert res.limits_after["past"] <= res.limits_before["past"], res.note
    no = RT.apply_tool(mesh, cad, "junction_rows", {"region": ids, "may_resplit_side": False})
    assert not no.ok or "far side resplit" not in no.note, no.note


class _RingFaces(RT.PlaneSurface):
    """A flat ring whose mid-surface is two faces split by the circle r = 4 (a fillet ring's line round a boss)."""

    def faces_at(self, P):
        P = np.atleast_2d(P)
        return (np.hypot(P[:, 0], P[:, 1]) > 4.0).astype(np.int64) + 1

    def to_line(self, P, fa, fb):
        Q = np.atleast_2d(np.asarray(P, dtype=float)).copy()
        r = np.maximum(np.hypot(Q[:, 0], Q[:, 1]), 1e-12)
        Q[:, 0] *= 4.0 / r
        Q[:, 1] *= 4.0 / r
        return Q


def test_junction_rows_round_a_closed_line_lay_both_bands_with_one_count():
    from scipy.spatial import Delaunay
    rng = np.random.default_rng(5)
    pts = []
    for r, n in ((2.0, 16), (6.0, 24)):
        pts += [(r * math.cos(2 * math.pi * i / n), r * math.sin(2 * math.pi * i / n)) for i in range(n)]
    for r in (2.9, 3.7, 4.4, 5.2):
        n = int(round(2 * math.pi * r / 0.9))
        a0 = rng.uniform(0, 1)
        pts += [(r * math.cos(2 * math.pi * (i + a0) / n), r * math.sin(2 * math.pi * (i + a0) / n)) for i in range(n)]
    xy = np.asarray(pts)
    tri = [t for t in Delaunay(xy).simplices if np.hypot(*xy[t].mean(axis=0)) > 2.0]
    k = len(tri)
    mesh = ShellMesh(xyz=np.column_stack([xy, np.zeros(len(xy))]), quads=np.zeros((0, 4), dtype=np.int64),
                     trias=np.asarray(tri, dtype=np.int64), wall=np.full(k, 1.0), mid=["M"] * k, part=["P"] * k)
    res = RT.apply_tool(mesh, _RingFaces((0, 0, 0), (0, 0, 1)), "junction_rows", {"region": list(range(k))})
    assert res.ok and res.frozen_ok, res.note
    assert "round a closed line" in res.note and res.after["trias"] <= 1, res.note
    X = res.mesh.xyz
    on = [v for v in range(len(X)) if abs(math.hypot(X[v][0], X[v][1]) - 4.0) < 1e-6]
    assert len(on) >= 16, len(on)                       # (the closed line: one count round, every node on it)
    for c in RT._conn(res.mesh):                        # (no element runs across the line)
        r = np.hypot(X[c][:, 0], X[c][:, 1])
        assert r.max() <= 4.0 + 1e-6 or r.min() >= 4.0 - 1e-6


def test_a_three_sided_area_is_laid_as_three_blocks_meeting_in_the_middle():
    from scipy.spatial import Delaunay
    flat = RT.PlaneSurface((0, 0, 0), (0, 0, 1))
    for nh, trias in ((6, 0), (7, 1)):
        pts = ([(float(i), 0.0) for i in range(7)] + [(0.0, float(j)) for j in range(1, 7)]
               + [(6.0 - 6.0 * i / nh, 6.0 * i / nh) for i in range(1, nh)]
               + [(x + 0.5, y + 0.5) for x in range(5) for y in range(5) if x + y < 4])
        xy = np.asarray(pts)
        tri = Delaunay(xy).simplices
        k = len(tri)
        mesh = ShellMesh(xyz=np.column_stack([xy, np.zeros(len(xy))]), quads=np.zeros((0, 4), dtype=np.int64),
                         trias=np.asarray(tri, dtype=np.int64), wall=np.full(k, 1.0), mid=["M"] * k, part=["P"] * k)
        res = RT.apply_tool(mesh, flat, "remesh_rows", {"region": list(range(k))})
        assert res.ok and res.frozen_ok, (nh, res.note)
        assert "three blocks" in res.note and res.after["trias"] == trias, (nh, res.note)


def test_rows_round_a_closed_strip_keep_both_loops():
    from scipy.spatial import Delaunay
    rng = np.random.default_rng(5)
    ring = lambda r, n, ph=0.0: [(r * np.cos(2 * np.pi * (i + ph) / n), r * np.sin(2 * np.pi * (i + ph) / n))  # noqa: E731
                                 for i in range(n)]
    pts = ring(5.0, 24) + ring(7.0, 32) + [(r * np.cos(t), r * np.sin(t)) for r, t in
                                           zip(rng.uniform(5.5, 6.5, 30), rng.uniform(0, 2 * np.pi, 30), strict=True)]
    xy = np.asarray(pts)
    tri = [t for t in Delaunay(xy).simplices if np.hypot(*xy[t].mean(axis=0)) > 5.0]
    k = len(tri)
    mesh = ShellMesh(xyz=np.column_stack([xy, np.zeros(len(xy))]), quads=np.zeros((0, 4), dtype=np.int64),
                     trias=np.asarray(tri, dtype=np.int64), wall=np.full(k, 1.0), mid=["M"] * k, part=["P"] * k)
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "remesh_rows", {"region": list(range(k))})
    assert res.ok and res.frozen_ok, res.note
    assert "round the band" in res.note and res.after["trias"] == 0, res.note
    assert res.limits_after["past"] <= res.limits_before["past"], res.note


def _patch(a, b, nl, nr, f, ni=7, nj=4, seed=0):
    """A four-sided patch of triangles: a nodes along t = 0, b along t = 1, nl and nr along s = 0 and s = 1, jittered
    inside points; Delaunay in (s, t), then put in space by f(s, t) -> xyz."""
    from scipy.spatial import Delaunay
    rng = np.random.default_rng(seed)
    st = ([(i / a, 0.0) for i in range(a + 1)] + [(i / b, 1.0) for i in range(b + 1)]
          + [(0.0, j / nl) for j in range(1, nl)] + [(1.0, j / nr) for j in range(1, nr)]
          + [((i + 0.5 + 0.2 * rng.uniform(-1, 1)) / ni, (j + 0.5 + 0.2 * rng.uniform(-1, 1)) / nj)
             for i in range(ni) for j in range(nj)])
    st = np.asarray(st)
    tri = Delaunay(st).simplices
    k = len(tri)
    xyz = np.asarray([f(s, t) for s, t in st])
    return ShellMesh(xyz=xyz, quads=np.zeros((0, 4), dtype=np.int64), trias=np.asarray(tri, dtype=np.int64),
                     wall=np.full(k, 1.0), mid=["M"] * k, part=["P"] * k)


class _Sphere:
    def __init__(self, R):
        self.R = R

    def project(self, P):
        P = np.atleast_2d(np.asarray(P, dtype=float))
        return P * (self.R / np.linalg.norm(P, axis=1))[:, None]

    def normal(self, p):
        return p / np.linalg.norm(p)

    def faces_at(self, P):
        return np.ones(len(np.atleast_2d(P)), dtype=np.int64)


class _CylinderN(_Cylinder):
    def normal(self, p):
        return np.asarray([p[0], 0.0, p[2]]) / math.hypot(p[0], p[2])


class _Hairpin:
    """A strip bent 180 degrees: the plane y = -r (x >= 0), a half cylinder of radius r round the z axis (x <= 0) and
    the plane y = r (x >= 0)."""

    def __init__(self, r):
        self.r = r

    def _parts(self, p):
        r = self.r
        a = np.asarray([max(p[0], 0.0), -r, p[2]])
        b = np.asarray([max(p[0], 0.0), r, p[2]])
        if p[0] <= 0 and math.hypot(p[0], p[1]) > 1e-12:
            c = np.asarray([p[0], p[1], 0.0]) * (r / math.hypot(p[0], p[1]))
            c[2] = p[2]
        else:
            c = np.asarray([0.0, math.copysign(r, p[1] if p[1] else 1.0), p[2]])
        return [(a, np.asarray([0.0, -1.0, 0.0])), (b, np.asarray([0.0, 1.0, 0.0])),
                (c, np.asarray([c[0], c[1], 0.0]) / r)]

    def project(self, P):
        P = np.atleast_2d(np.asarray(P, dtype=float))
        return np.asarray([min(self._parts(p), key=lambda q: np.linalg.norm(q[0] - p))[0] for p in P])

    def normal(self, p):
        return min(self._parts(p), key=lambda q: np.linalg.norm(q[0] - p))[1]

    def faces_at(self, P):
        return np.ones(len(np.atleast_2d(P)), dtype=np.int64)


def _rows_follow_the_wall(res, cad):
    """Every new element on the surface and turned one way against the surface's own normal (no fold)."""
    X, conn = res.mesh.xyz, RT._conn(res.mesh)
    vs = sorted({v for e in res.touched for v in conn[e]})
    assert np.abs(cad.project(X[vs]) - X[vs]).max() < 1e-6
    s = [RT._min_jac(X[conn[e]], cad.normal(X[conn[e]].mean(axis=0))) for e in res.touched]
    assert min(s) > 0.05 or max(s) < -0.05, (min(s), max(s))


def test_rows_on_a_strongly_curved_wall_are_laid_in_space_and_follow_it():
    # (a cylinder patch bent through 160 degrees, 12 elements along the bottom and 6 along the top)
    R = 5.0
    cyl = _CylinderN(R)
    mesh = _patch(12, 6, 3, 3, lambda s, t: (R * math.sin((s - 0.5) * 2.8), 4.0 * t, R * math.cos((s - 0.5) * 2.8)))
    res = RT.apply_tool(mesh, cyl, "remesh_rows", {"region": list(range(mesh.n_elements))})
    assert res.ok and res.frozen_ok, res.note
    assert "laid in space" in res.note and "template" in res.note and res.after["trias"] == 0, res.note
    assert res.limits_after["past"] <= res.limits_before["past"], res.note
    _rows_follow_the_wall(res, cyl)
    # (a sphere cap, 110 x 90 degrees: double curved, no flat map without stretch)
    Rs = 6.0
    sph = _Sphere(Rs)

    def cap(s, t):
        lo, la = (s - 0.5) * math.radians(110), (t - 0.5) * math.radians(90)
        return (Rs * math.cos(la) * math.sin(lo), Rs * math.sin(la), Rs * math.cos(la) * math.cos(lo))
    for a, b in ((8, 8), (10, 8)):
        mesh = _patch(a, b, 6, 6, cap, ni=8, nj=6)
        res = RT.apply_tool(mesh, sph, "remesh_rows", {"region": list(range(mesh.n_elements))})
        assert res.ok and res.frozen_ok, (a, b, res.note)
        assert res.after["trias"] == 0, (a, b, res.note)
        _rows_follow_the_wall(res, sph)


def test_rows_round_a_180_degree_bend_follow_the_strip():
    r, Ls, w = 2.0, 6.0, 2.0
    pin = _Hairpin(r)
    Lt = 2 * Ls + math.pi * r

    def bend(s, t):
        u = s * Lt
        if u <= Ls:
            x, y = Ls - u, -r
        elif u <= Ls + math.pi * r:
            al = -math.pi / 2 - (u - Ls) / r
            x, y = r * math.cos(al), r * math.sin(al)
        else:
            x, y = u - Ls - math.pi * r, r
        return (x, y, w * t)
    mesh = _patch(24, 16, 2, 2, bend, ni=20, nj=2)
    ids = list(range(mesh.n_elements))
    res = RT.apply_tool(mesh, pin, "remesh_rows", {"region": ids})          # (24 -> 16: template rows round the bend)
    assert res.ok and res.frozen_ok, res.note
    assert "laid in space" in res.note and res.after["trias"] == 0, res.note
    _rows_follow_the_wall(res, pin)
    plain = RT.apply_tool(mesh, pin, "strip_rows", {"region": ids})        # (a free long side resplit: plain rows)
    assert plain.ok and plain.frozen_ok and "resplit" in plain.note and plain.after["trias"] == 0, plain.note
    _rows_follow_the_wall(plain, pin)


def test_the_batched_mid_surface_projection_and_the_surface_helpers_agree_with_the_plain_ones():
    P = np.asarray([[0.3, 0.2, 0.9], [2.0, -1.0, 0.5], [0.1, 0.1, -0.2]])
    A, B, C = np.zeros((3, 3)), np.tile([1.0, 0.0, 0.0], (3, 1)), np.tile([0.0, 1.0, 0.0], (3, 1))
    Q = RT._tri_closest(P, A, B, C)
    assert np.allclose(Q, [[0.3, 0.2, 0.0], [1.0, 0.0, 0.0], [0.1, 0.1, 0.0]])
    plane = RT.PlaneSurface((0, 0, 0), (0, 0, 1))
    assert np.allclose(RT._proj(plane, P), plane.project(P))
    assert RT._fast(plane) is plane and RT._fast(None) is None


def test_rows_pick_their_corners_from_the_sharpest_turns_wherever_they_sit_round_the_loop():
    # (a 12 x 4 plate whose bottom edge is a sawtooth: 23 turns of 53 degrees, met first round the loop; the real
    # corners turn 63-90 degrees)
    from scipy.spatial import Delaunay
    saw = [(0.5 * i, -0.25 * (i % 2)) for i in range(25)]
    pts = saw + [(12.0, float(j)) for j in range(1, 5)] + [(float(i), 4.0) for i in range(11, -1, -1)] + \
        [(0.0, float(j)) for j in range(3, 0, -1)] + [(x + 0.5, y + 0.5) for x in range(12) for y in range(4)]
    xy = np.asarray(pts)

    def below(c):
        return c[1] < np.interp(c[0], [p[0] for p in saw], [p[1] for p in saw]) - 1e-9
    tri = [t for t in Delaunay(xy).simplices if not below(xy[t].mean(axis=0))]
    k = len(tri)
    mesh = ShellMesh(xyz=np.column_stack([xy, np.zeros(len(xy))]), quads=np.zeros((0, 4), dtype=np.int64),
                     trias=np.asarray(tri, dtype=np.int64), wall=np.full(k, 1.0), mid=["M"] * k, part=["P"] * k)
    reg = frozenset(range(k))
    lp = RT._region_boundary(mesh, reg)[0]
    real = sorted(lp.nodes.index(int(np.argmin(np.linalg.norm(xy - c, axis=1))))
                  for c in ((0, 0), (12, 0), (12, 4), (0, 4)))
    # (the candidates as a loop may list them: the sawtooth's turns first, the real corners last)
    cand = sorted(set(lp.corners) - set(real)) + real
    assert len(cand) > RT.CORNER_CANDIDATES
    assert RT._four_corners(mesh, reg, RT.Loop(lp.nodes, cand, True)) == real


def test_cross_features_leaves_a_face_part_as_it_was_when_its_new_elements_stand_past_the_limits(monkeypatch):
    mesh = _plate()
    tri_ids = list(range(len(mesh.quads), mesh.n_elements))      # (triangles across the line at x = 5)
    cad = _TwoFaces((0, 0, 0), (0, 0, 1))
    real = RT.REGION_TOOLS["remesh_rows"]["run"]

    def rows(m, c, args):            # (the part on face 2 gets a fan of slivers from one corner: no inside node to mend)
        reg = RT._ids(args["region"])
        X, conn = m.xyz, RT._conn(m)
        if X[conn[min(reg)]].mean(axis=0)[0] < 5.0:
            return real(m, c, args)
        lp = RT._region_boundary(m, reg)[0].nodes
        fan = [[lp[0], lp[i], lp[i + 1]] for i in range(1, len(lp) - 1)]
        out, new, remap = RT._rebuild(m, frozenset(reg), np.zeros((0, 3)), [], fan)
        return RT.ToolResult(True, out, touched=new, note="fan")
    monkeypatch.setitem(RT.REGION_TOOLS, "remesh_rows", dict(RT.REGION_TOOLS["remesh_rows"], run=rows))
    monkeypatch.setattr(RT, "_junction_rows", lambda m, c, a: RT.ToolResult(False, m, note="no junction"))
    res = RT.apply_tool(mesh, cad, "remesh_rows", {"region": tri_ids, "cross_features": True})
    assert res.ok and res.frozen_ok, res.note
    assert "left as it was: its new elements would stand" in res.note and "fan" in res.note, res.note
    assert res.limits_after["past"] <= res.limits_before["past"], res.note
    C = np.asarray([res.mesh.xyz[c].mean(axis=0) for c in RT._conn(res.mesh)])
    assert all(C[e][0] < 5.0 for e in res.touched)       # (only face 1's part redone)


def test_rows_respace_a_very_uneven_side_and_relay_the_row_beyond():
    # (a 12 x 3 block of triangles over a plain row of quads; the shared side's 12 edges run 0.25 to 2 mm, the top
    # side even: plain rows would inherit the unevenness)
    from scipy.spatial import Delaunay
    xs = np.cumsum([0.0] + [0.25, 0.25, 0.25, 0.25, 2.0, 2.0, 2.0, 2.0, 0.75, 0.75, 0.75, 0.75])
    xs = xs * 12.0 / xs[-1]
    pts = ([(x, 0.0) for x in xs] + [(float(i), 3.0) for i in range(13)] + [(0.0, 1.0), (0.0, 2.0), (12.0, 1.0),
                                                                          (12.0, 2.0)]
           + [(i + 0.5, j + 0.5) for i in range(12) for j in range(3)])
    xy = np.asarray(pts)
    tri = Delaunay(xy).simplices.tolist()
    xyz = [(x, y, 0.0) for x, y in xy] + [(x, -1.5 * (r + 1), 0.0) for r in range(3) for x in xs]
    quads = [[len(xy) + 13 * r + i, len(xy) + 13 * r + i + 1, (len(xy) + 13 * (r - 1) if r else 0) + i + 1,
              (len(xy) + 13 * (r - 1) if r else 0) + i] for r in range(3) for i in range(12)]
    k = len(quads) + len(tri)
    mesh = ShellMesh(xyz=np.asarray(xyz), quads=np.asarray(quads, dtype=np.int64), trias=np.asarray(tri, dtype=np.int64),
                     wall=np.full(k, 1.0), mid=["M"] * k, part=["P"] * k)
    ids = list(range(len(quads), k))
    flat = RT.PlaneSurface((0, 0, 0), (0, 0, 1))
    plain = RT.apply_tool(mesh, flat, "remesh_rows", {"region": ids, "allow_more_past": True})
    res = RT.apply_tool(mesh, flat, "remesh_rows", {"region": ids, "may_resplit_side": "any", "relay_rows": 3})
    assert res.ok and res.frozen_ok, res.note
    assert "spaced again evenly (12 elements" in res.note and "relaid" in res.note, res.note
    assert res.after["trias"] == 0 and res.limits_after["past"] <= res.limits_before["past"], res.note
    # (the new side's edges about even; the rows inside no worse off than rows that kept the uneven side)
    X = res.mesh.xyz
    side = sorted((v for v in range(len(X)) if abs(X[v][1]) < 1e-9), key=lambda v: X[v][0])
    d = np.diff([X[v][0] for v in side])
    assert d.max() / d.min() < 1.5, d
    assert res.limits_after["past"] <= plain.limits_after["past"]


def test_rows_when_both_pairs_of_sides_differ_cut_the_area_in_two_blocks():
    from scipy.spatial import Delaunay
    W, H, a, b, l, r = 8.0, 6.0, 8, 4, 6, 4            # (bottom 8, top 4, left 6, right 4 elements)
    pts = ([(W * i / a, 0.0) for i in range(a + 1)] + [(W * i / b, H) for i in range(1, b)]
           + [(0.0, H * j / l) for j in range(1, l + 1)] + [(W, H * j / r) for j in range(1, r + 1)])
    xy = np.unique(np.round(np.asarray(pts), 9), axis=0)
    tri = Delaunay(xy).simplices
    k = len(tri)
    mesh = ShellMesh(xyz=np.column_stack([xy, np.zeros(len(xy))]), quads=np.zeros((0, 4), dtype=np.int64),
                     trias=np.asarray(tri, dtype=np.int64), wall=np.full(k, 1.0), mid=["M"] * k, part=["P"] * k)
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "remesh_rows",
                        {"region": list(range(k)), "corners": None})
    assert res.ok and res.frozen_ok, res.note
    assert "cut across into two blocks" in res.note, res.note
    assert res.after["trias"] <= 1 and res.limits_after["past"] <= res.limits_before["past"], res.note


def test_hole_zone_rim_counts_the_loop_sets_when_near_and_one_tidy_row_when_far():
    # (a loop near the hole's own count sets the rim's count itself: no count change at all)
    opts = RT._zone_rims([4, 4, 4, 4], 12, 8, 40)
    assert opts[0] == ([4, 4, 4, 4], 0.0)
    # (a loop twice the hole's count: half of it a side, one tidy row of 2:1 cells, weighs little; the hole's own count
    # (a rougher change) weighs in full)
    opts = RT._zone_rims([8, 8, 8, 8], 12, 8, 40)
    assert ([8, 8, 8, 8], 0.0) not in opts
    half = next(w for m, w in opts if m == [4, 4, 4, 4])
    rough = next(w for m, w in opts if m == 12)
    assert half < 0.25 * rough
    # (each side's share has its side's parity: 7 -> 5 in one 2:1 row, never 7 -> 4 (a triangle))
    assert next(m for m, _w in RT._zone_rims([7, 5, 7, 5], 8, 8, 40) if isinstance(m, list) and m != [7, 5, 7, 5]) \
        == [5, 3, 5, 3]
    # (a pair of opposite sides taken to one count in one 2:1 row: same parity, at least half of each, the 2:1 cells
    # spread thin on both sides - 9 and 5 meet at 7, not at 5 (two 2:1 cells side by side on a 5-element side))
    assert RT._strip_count(9, 5) == 7 and RT._strip_count(7, 7) == 7 and RT._strip_count(8, 6) == 6
    assert RT._strip_count(6, 9) is None and RT._strip_count(12, 5) is None


def test_hole_grid_strips_only_the_loop_sides_whose_counts_differ():
    # (opposite sides alike: no strip, the grid is the loop's own rows)
    assert RT._strip_plan([4, 6, 4, 6]) == ([0, 0, 0, 0], 4, 6)
    # (one pair differs, 5 against 7: a strip on one side of it takes the change; the grid loses a node off the ends
    # of the two sides beside it)
    e, nb, nc = RT._strip_plan([9, 5, 9, 7])
    assert sum(e) == 1 and e[0] == e[2] == 0 and nb == 8 and nc in (5, 7)
    # (a pair of opposite counts of different parity: one triangle is forced - the strip takes it, on one side only)
    e, nb, nc = RT._strip_plan([4, 5, 4, 6])
    assert e[0] == e[2] == 0 and e[1] + e[3] == 1 and nb == 3


def test_hole_grid_sets_the_hole_in_a_box_of_rows_run_straight_through_the_loop():
    # (an 8 x 8 loop of 1 mm rows round a hole of 1.3 mm radius (16 rim nodes): the reference look - the rows run
    # straight through, the hole sits in a box of them with an O-grid inside; no triangle, no knot but the box's
    # four corners)
    sq = ([(i, 0) for i in range(8)] + [(8, j) for j in range(8)] + [(8 - i, 8) for i in range(8)]
          + [(0, 8 - j) for j in range(8)])
    O = np.asarray(sq, dtype=float)
    lp = list(range(100, 132))
    uv = {v: O[k] for k, v in enumerate(lp)}
    U = np.asarray([(4 + 1.3 * np.cos(t), 4 + 1.3 * np.sin(t)) for t in np.linspace(0, 2 * np.pi, 16, endpoint=False)])
    got = RT._zone_grid(U, U.mean(axis=0), O, [0, 8, 16, 24], [8, 8, 8, 8], lp, uv, 2, 1.0, 12, 50, 12)
    assert got
    bad, P, quads, trias, info = min(got, key=lambda t: t[0])
    nb, nc, di, dj, strip = info["grid"]
    assert (nb, nc, strip) == (8, 8, False) and not trias and info["knots"] == 0
    assert info["rim"] == 2 * (di + dj) and 12 <= info["rim"] <= 24 and info["tidy"]
    # (every cell a quad that does not fold; every loop node keeps its place)
    assert RT._quad_worst(np.asarray([[P[k[1]] if isinstance(k, tuple) else uv[k] for k in q] for q in quads])) < 60


def _two_hole_plate():
    """A 16 x 10 plate of 1 mm quads with two round holes (12 rim nodes, r 1 mm) at (5.5, 5) and (10, 5) - 2.5 mm
    apart rim to rim - the cells within 1.6 mm of either gone, the gaps filled with triangles (a knotty patch)."""
    from matplotlib.path import Path as MP
    from scipy.spatial import Delaunay
    mp = _plate(16, 10, tri_block=((0, 0), (0, 0)))
    X = mp.xyz.copy()
    cs = [np.array([5.5, 5.0]), np.array([10.0, 5.0])]
    cq = np.asarray([X[q].mean(axis=0)[:2] for q in mp.quads])
    keep = [i for i in range(len(mp.quads)) if min(np.linalg.norm(cq[i] - c) for c in cs) > 1.6]
    used = sorted({v for i in keep for v in mp.quads[i]})
    rings = [np.asarray([(c[0] + np.cos(a), c[1] + np.sin(a), 0.0) for a in np.linspace(0, 2 * np.pi, 12,
                                                                                           endpoint=False)])
             for c in cs]
    Q = mp.quads[keep]
    bnd = [v for v in used if min(np.linalg.norm(X[v][:2] - c) for c in cs) < 2.8]
    ring = np.vstack(rings)
    pts = np.vstack([X[bnd][:, :2], ring[:, :2]])
    polys = [X[q][:, :2] for q in Q]
    ok = []
    for t in Delaunay(pts).simplices:
        cc = pts[t].mean(axis=0)
        if min(np.linalg.norm(cc - c) for c in cs) < 1.0 or any(
                MP(p).contains_point(cc) for p in polys if np.linalg.norm(p.mean(axis=0) - cc) < 1.5):
            continue
        # (no triangle spanning a hole: all three corners on one rim)
        if all(i >= len(bnd) for i in t) and len({(i - len(bnd)) // 12 for i in t}) == 1:
            continue
        ok.append(t)
    nid = dict(enumerate(bnd)) | {len(bnd) + i: len(X) + i for i in range(len(ring))}
    xyz = np.vstack([X, ring])
    T = np.asarray([[nid[int(a_)] for a_ in t] for t in ok])
    k = len(Q) + len(T)
    return ShellMesh(xyz=xyz, quads=Q, trias=T, wall=np.full(k, 1.0), mid=["M"] * k, part=["P"] * k), len(X)


def test_two_holes_close_together_are_laid_in_one_zone_each_in_its_own_box():
    mesh, r0 = _two_hole_plate()
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings", {"hole": [r0], "rings": 2})
    assert res.ok and res.frozen_ok, res.note
    assert "2 holes close together set in one zone" in res.note, res.note
    assert res.after["trias"] == 0 and res.limits_after["past"] <= res.limits_before["past"], res.note
    # (both holes ringed: every node of the first ring round each rim has four quads round it)
    conn = RT._conn(res.mesh)
    ne = RT._node_elems(conn)
    X = res.mesh.xyz
    rims = [lp for lp in RT._loops(conn, frozenset(range(len(conn))))
            if min(np.linalg.norm(X[lp].mean(axis=0)[:2] - c) for c in ((5.5, 5.0), (10.0, 5.0))) < 0.2]
    assert len(rims) == 2
    for r in rims:
        hole = set(r)
        r1 = {e for e in range(len(conn)) if set(conn[e]) & hole}
        n1 = {v for e in r1 for v in conn[e]} - hole
        assert all(len(conn[e]) == 4 for e in r1) and all(len(ne[v]) == 4 for v in n1), res.note


def test_a_hole_on_a_narrow_floor_takes_its_small_loops_count():
    # (a hole filling a floor 3 elements wide between two feature lines: its loop (16 nodes, the long sides on the
    # feature lines) is twice the hole's own count of 8 - the loop sets the rim's count, one O-grid, no template)
    opts = RT._zone_rims([3, 4, 3, 6], 8, 8, 40)
    assert opts[0] == ([3, 4, 3, 6], 0.0)
    # (much further apart, it does not: a far loop never sets a fine rim)
    assert all(m != [6, 8, 6, 8] for m, _w in RT._zone_rims([6, 8, 6, 8], 8, 8, 40))


def _notched_strip():
    """A 40 x 2 mm strip of triangles, its left end rounded (no turn over 40 degrees) and a 1 mm deep notch in its top
    side near the right end: every sharp turn of its edge sits at the right end."""
    from scipy.spatial import Delaunay
    h = 0.5
    edge = [(1.0 + h * i, 0.0) for i in range(79)] + [(40.0, h * j) for j in range(4)]
    edge += [(40.0 - h * i, 2.0) for i in range(8)] + [(36.0, 2.0 - h * j) for j in range(2)]
    edge += [(36.0 - h * i, 1.0) for i in range(10)] + [(31.0, 1.0 + h * j) for j in range(2)]
    edge += [(31.0 - h * i, 2.0) for i in range(60)]
    edge += [(1.0 + math.cos(a), 1.0 + math.sin(a)) for a in np.linspace(math.pi / 2, 1.5 * math.pi, 6)[:-1]]

    def inside(p):
        c = False
        for (x1, y1), (x2, y2) in zip(edge, edge[1:] + edge[:1], strict=True):
            if (y1 > p[1]) != (y2 > p[1]) and p[0] < x1 + (p[1] - y1) * (x2 - x1) / (y2 - y1):
                c = not c
        return c
    rng = np.random.default_rng(5)
    inner = [(x + 0.04 * rng.uniform(-1, 1), y + 0.04 * rng.uniform(-1, 1))
             for x in np.arange(1.0, 40.0, h) for y in (0.5, 1.0, 1.5)
             if inside((x, y)) and min(math.dist((x, y), e) for e in edge) > 0.3]
    xy = np.asarray(edge + inner)
    tri = [t for t in Delaunay(xy).simplices if inside(xy[t].mean(axis=0))]
    k = len(tri)
    mesh = ShellMesh(xyz=np.column_stack([xy, np.zeros(len(xy))]), quads=np.zeros((0, 4), dtype=np.int64),
                     trias=np.asarray(tri, dtype=np.int64), wall=np.full(k, 1.0), mid=["M"] * k, part=["P"] * k)
    return mesh, xy


def test_a_long_thin_strip_takes_its_corners_at_its_two_far_ends_whatever_notch_it_has():
    mesh, xy = _notched_strip()
    reg = frozenset(range(mesh.n_elements))
    lp = RT._region_boundary(mesh, reg)[0]
    assert len(lp.corners) >= 4
    assert all(xy[lp.nodes[i]][0] > 30.0 for i in lp.corners)          # (the sharp turns: all at the right end)
    asp = RT._strip_shape(mesh, reg, lp)[0]
    assert asp > RT.STRIP_ASPECT, asp
    ci = RT._strip_corners(mesh, reg, lp)
    xs = sorted(float(xy[lp.nodes[i]][0]) for i in ci)
    assert xs[0] < 1.5 and xs[1] < 1.5 and xs[2] > 39.9 and xs[3] > 39.9, xs
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "remesh_rows",
                        {"region": sorted(reg), "may_resplit_side": "any"})
    assert res.ok and res.frozen_ok, res.note
    assert "strip's two far ends" in res.note, res.note
    assert res.after["trias"] <= 4 and res.limits_after["past"] <= res.limits_before["past"], res.note


def test_block_corners_weigh_balance_and_junction_chains_find_a_strips_far_end():
    # (a junction side that is a strip 40 mm long running off a 2 mm line, its far end rounded, a notch on its long
    # side: the chain's corners go to the far end, not to the notch)
    left =[(0.0, -0.5 * i) for i in range(40)] + [(0.5, -20.0), (0.5, -20.5), (0.0, -21.0)]
    left += [(0.0, -21.0 - 0.5 * i) for i in range(1, 38)]
    arc = [(1.0 + math.cos(a), -40.0 + math.sin(a)) for a in np.linspace(math.pi, 2 * math.pi, 8)[1:-1]]
    right = [(2.0, -40.0 + 0.5 * i) for i in range(81)]
    U = np.asarray(left + arc + right)
    i, j = RT._chain_corners(U)
    assert U[i][1] < -38.0 and U[j][1] < -38.0, (U[i], U[j])


def test_a_resplit_that_misses_the_limits_by_a_little_spreads_its_change_over_more_rows_beyond(monkeypatch):
    mesh, ids = _block(12, 4, 2, below=3)
    reg = frozenset(ids)
    lp = RT._region_boundary(mesh, reg)[0]
    sides = RT._sides_of(lp.nodes, [lp.nodes[i] for i in RT._four_corners(mesh, reg, lp)])
    seen = []

    class _Fake:
        def __init__(self, taken):
            self.taken = taken

    def lay(m, c, r, s, k, n, lay_, nsides, taken):          # (one row beyond: one element past; two or more: none)
        seen.append(taken)
        return RT.ToolResult(True, _Fake(taken), touched=[0], note=f"taken {taken}")
    monkeypatch.setattr(RT, "_resplit_lay", lay)
    monkeypatch.setattr(RT, "_mend", lambda m, c, t: m)
    monkeypatch.setattr(RT, "_past_of", lambda m, ids: (1 if m.taken == 1 else 0) if isinstance(m, _Fake) else 0)
    got = RT._rows_resplit(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), reg, sides, 0, relay=1)
    assert isinstance(got, RT.ToolResult) and got.note == "taken 2", (got, seen)
    assert seen[-1] == 2 and 1 in seen


def test_hole_zone_takes_the_users_own_rim_count():
    # ("finer at this hole": the user's rim count is kept within one step of 4 either way)
    mesh, r0 = _round_hole_plate(fan_rows=False)
    for want in (16, 28):
        res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                            {"hole": [r0], "rings": 2, "rim_count": want})
        assert res.ok and res.frozen_ok and "hole zone" in res.note, res.note
        rim_n = int(re.search(r"rim laid again with (\d+) divisions", res.note).group(1))
        assert want - 4 <= rim_n <= want + 4, res.note
