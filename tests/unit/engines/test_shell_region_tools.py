"""SHMESH-182: the region tools keep their contract - new mesh, frozen edge, never a raise."""
import math
import re

import numpy as np
import pytest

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


def _rim_n(note: str) -> int:
    """The hole's new rim count, as the note gives it (a zone's divisions, or a panel washer's cells)."""
    m = re.search(r"rim laid again with (\d+) divisions", note) or re.search(r"a washer of (\d+) cells", note)
    return int(m.group(1))


def test_hole_zone_lays_one_o_grid_from_the_rim_out_to_a_loop_of_the_panels_rows():
    for fan in (False, True):
        mesh, r0 = _round_hole_plate(fan_rows=fan)
        res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                            {"hole": [r0]})
        # (the whole plate is the hole's panel: laid as one grid, the hole in a box of it - or, failing that, a zone)
        assert res.ok and res.frozen_ok and ("whole panel" in res.note or "hole zone" in res.note), res.note
        assert res.after["trias"] == 0 and ("1 ring(s)" in res.note or "one ring" in res.note), res.note
        assert res.limits_after["past"] <= res.limits_before["past"], res.note
        # (the rim's count comes from the hole - 8.2 mm round, 1 mm elements: a bolt hole's 10 - or from the box of
        # the panel's rows it sits in, never from a far loop)
        rim_n = _rim_n(res.note)
        assert 10 <= rim_n <= 24, res.note
        conn = RT._conn(res.mesh)
        ne = RT._node_elems(conn)
        tch = set(res.touched)
        cz = mesh.xyz[r0:].mean(axis=0)
        loops = sorted(RT._loops(conn, frozenset(tch)),
                       key=lambda lp: float(np.mean(np.linalg.norm(res.mesh.xyz[lp] - cz, axis=1))))
        hole, edge = set(loops[0]), loops[-1]
        # (the washer and the row past it: all quads, no knot - no 2:1 cell within two rows of the washer)
        r1 = {e for e in tch if set(conn[e]) & hole}
        n1 = {v for e in r1 for v in conn[e]} - hole
        r2 = {e for e in tch if set(conn[e]) & n1} - r1
        n2 = {v for e in r2 for v in conn[e]} - hole - set(edge)
        assert all(len(conn[e]) == 4 for e in r1 | r2), res.note
        # (only the box's four corners - an O-grid's own - without four elements round them)
        assert sum(1 for v in n1 | n2 if v not in edge and len(ne[v]) != 4) <= 4, res.note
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
        rim_n = _rim_n(res.note)
        assert want - 4 <= rim_n <= want + 4, res.note


def _fan_hole_plate(fan_rows=False):
    """A 12 x 12 plate of 1 mm quads with a small round hole (8 rim nodes, r 0.35 mm) at the node (6, 6): the 2 x 2
    cells round it replaced by 8 quads fanning from the rim out to the square's 8 nodes - all quads, but no ring: the
    square's corners keep five elements. fan_rows: bent into a fan as _round_hole_plate."""
    mp = _plate(12, 12, tri_block=((0, 0), (0, 0)))
    X = mp.xyz.copy()
    cq = np.asarray([X[q].mean(axis=0) for q in mp.quads])
    keep = [i for i in range(len(mp.quads)) if np.max(np.abs(cq[i][:2] - (6, 6))) > 1.0]
    sq = [(5, 5), (6, 5), (7, 5), (7, 6), (7, 7), (6, 7), (5, 7), (5, 6)]
    b = [j * 13 + i for i, j in sq]
    r0 = len(X)
    ang = [np.arctan2(j - 6, i - 6) for i, j in sq]
    ring = np.asarray([(6 + 0.35 * np.cos(a), 6 + 0.35 * np.sin(a), 0.0) for a in ang])
    Q = [list(mp.quads[i]) for i in keep]
    Q += [[r0 + k, b[k], b[(k + 1) % 8], r0 + (k + 1) % 8] for k in range(8)]
    xyz = np.vstack([X, ring])
    if fan_rows:
        r, a = 30.0 + xyz[:, 1], (xyz[:, 0] - 6.0) / 36.0
        xyz = np.column_stack([r * np.sin(a), r * np.cos(a), np.zeros(len(xyz))])
    k = len(Q)
    return ShellMesh(xyz=xyz, quads=np.asarray(Q), trias=np.zeros((0, 3), dtype=int), wall=np.full(k, 1.0),
                     mid=["M"] * k, part=["P"] * k), r0


def test_a_small_hole_in_a_fan_with_no_ring_gets_rings():
    # (all quads round it but no ring - its square's corners keep five elements: the zone's own structured knots
    # never keep it ringless; it must end with full rings, no triangle, no more cells past the limits)
    for fan in (False, True):
        mesh, r0 = _fan_hole_plate(fan_rows=fan)
        rim = RT._hole_loop(mesh, [r0])
        assert not RT._full_rings(mesh, rim)
        res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings", {"hole": [r0], "rings": 2})
        assert res.ok and res.frozen_ok, res.note
        assert res.after["trias"] == 0 and res.limits_after["past"] <= res.limits_before["past"], res.note
        conn = RT._conn(res.mesh)
        hole = min(RT._loops(conn, frozenset(range(len(conn)))), key=len)
        assert RT._full_rings(res.mesh, hole), res.note


class _FourFaces(RT.PlaneSurface):
    """A flat plate whose mid-surface is four faces, split at x = 6 and y = 6 (two feature lines crossing)."""

    def faces_at(self, P):
        P = np.atleast_2d(P)
        return (P[:, 0] > 6.0).astype(np.int64) + 2 * (P[:, 1] > 6.0).astype(np.int64)


def test_a_hole_crossed_by_face_lines_gets_one_ring_sector_per_face():
    # (the small hole at (6, 6) sits where two face lines cross: the rings run on round it across the lines, a node
    # on each, and no new element spans a line - each sector stays on its own face)
    mesh, r0 = _fan_hole_plate()
    res = RT.apply_tool(mesh, _FourFaces((0, 0, 0), (0, 0, 1)), "set_hole_rings", {"hole": [r0], "rings": 2})
    assert res.ok and res.frozen_ok and "4 sectors" in res.note, res.note
    assert res.after["trias"] == 0 and res.limits_after["past"] <= res.limits_before["past"], res.note
    conn = RT._conn(res.mesh)
    hole = min(RT._loops(conn, frozenset(range(len(conn)))), key=len)
    assert RT._full_rings(res.mesh, hole), res.note
    X = res.mesh.xyz
    for e in res.touched:
        P = X[conn[e]]
        for ax in (0, 1):
            assert P[:, ax].min() >= 6.0 - 1e-4 or P[:, ax].max() <= 6.0 + 1e-4, (e, P)     # (to round-off)


def _ringed_hole_with_a_triangle_circle(one_ring=False):
    """A round hole (r 1 mm, 12 rim nodes) with two full rings of 12 quads (one_ring: one), then a circle of 36
    triangles taking the count to 24, then two rows of 24 quads out to the plate's round edge (r 3.4 mm)."""
    rad = [1.0, 1.35, 1.7, 2.3, 2.85, 3.4]
    cnt = [12, 12, 12, 24, 24, 24]
    if one_ring:
        del rad[2], cnt[2]
    t = len(cnt) - 4                              # (the layer the triangles start from)
    xyz, ids = [], []
    for r, k in zip(rad, cnt, strict=True):
        ids.append(list(range(len(xyz), len(xyz) + k)))
        xyz += [(r * np.cos(a), r * np.sin(a), 0.0) for a in np.linspace(0, 2 * np.pi, k, endpoint=False)]
    Q, T = [], []
    for j in [j for j in range(len(cnt) - 1) if j != t]:
        a, b = ids[j], ids[j + 1]
        k = len(a)
        Q += [[a[i], b[i], b[(i + 1) % k], a[(i + 1) % k]] for i in range(k)]
    a, b = ids[t], ids[t + 1]
    for i in range(12):
        T += [[a[i], b[2 * i], b[2 * i + 1]], [a[i], b[2 * i + 1], a[(i + 1) % 12]],
              [a[(i + 1) % 12], b[2 * i + 1], b[(2 * i + 2) % 24]]]
    k = len(Q) + len(T)
    return ShellMesh(xyz=np.asarray(xyz), quads=np.asarray(Q), trias=np.asarray(T), wall=np.full(k, 1.0),
                     mid=["M"] * k, part=["P"] * k), ids


def test_a_ringed_hole_keeps_its_rings_and_its_triangle_circle_becomes_one_2_to_1_row():
    mesh, ids = _ringed_hole_with_a_triangle_circle()
    assert RT._full_rings(mesh, ids[0])
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings", {"hole": ids[0][:1], "rings": 2})
    assert res.ok and res.frozen_ok and "2 full ring(s) kept" in res.note, res.note
    assert res.after["trias"] == 0 and res.limits_after["past"] <= res.limits_before["past"], res.note
    # (the rings stand as they were: their nodes unmoved)
    for v in ids[1] + ids[2]:
        assert np.min(np.linalg.norm(res.mesh.xyz - mesh.xyz[v], axis=1)) < 1e-9
    # (one ring with triangles right past it - the first row out is knotty, so no full ring by the strict test -
    # still ends all quads)
    mesh, ids = _ringed_hole_with_a_triangle_circle(one_ring=True)
    assert not RT._full_rings(mesh, ids[0])
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings", {"hole": ids[0][:1], "rings": 2})
    assert res.ok and res.frozen_ok and res.after["trias"] == 0, res.note


def test_a_ringless_holes_zone_may_not_bring_more_rough_knots_than_flaws_stood_there():
    conn = [[0, 1, 2, 3], [1, 4, 2]]
    S = [0, 1]
    tidy = (1.0, [], [], [], {"tidy": True, "knots": 9})
    rough = (1.0, [], [], [], {"tidy": False, "knots": 9})
    assert RT._zone_ringless_ok(conn, S, tidy, (0.5, 3))          # (tidy 2:1 knots: a ring's own, not counted)
    assert not RT._zone_ringless_ok(conn, S, rough, (0.5, 3))     # (rough count change: free-fill-like)
    assert RT._zone_ringless_ok(conn, S, rough, (0.5, 9))


def _holes_plate(nx, ny, holes, h=1.0, xs=None, ys=None):
    """An nx-by-ny plate of h mm quads (or of columns at xs, rows at ys) with round holes (cx, cy, r, rim nodes), the
    cells near each cut out and the gap filled with triangles (a knotty start); returns (mesh, first rim node of each
    hole)."""
    xs = np.arange(nx + 1) * h if xs is None else np.asarray(xs, dtype=float)
    ys = np.arange(ny + 1) * h if ys is None else np.asarray(ys, dtype=float)
    nx, ny = len(xs) - 1, len(ys) - 1
    W, H = xs[-1], ys[-1]
    X = np.asarray([(xs[i], ys[j], 0.0) for j in range(ny + 1) for i in range(nx + 1)], dtype=float)
    Q = [[j * (nx + 1) + i, j * (nx + 1) + i + 1, (j + 1) * (nx + 1) + i + 1, (j + 1) * (nx + 1) + i]
         for j in range(ny) for i in range(nx)]
    assert W > 0 and H > 0
    return _punched(X, Q, holes, h)


def _punched(X, Q, holes, h):
    """Quads Q on nodes X with round holes (cx, cy, r, rim nodes) cut in: the cells near each dropped, the gap filled
    with triangles; (mesh, first rim node of each hole)."""
    from matplotlib.path import Path as MP
    from scipy.spatial import Delaunay
    cq = np.asarray([X[q].mean(axis=0) for q in Q])
    keep = [Q[i] for i in range(len(Q)) if all(np.linalg.norm(cq[i, :2] - (cx, cy)) >= r + 0.9 * h
                                               for cx, cy, r, _n in holes)]
    xyz, firsts = X, []
    for cx, cy, r, nr in holes:
        firsts.append(len(xyz))
        xyz = np.vstack([xyz, [(cx + r * np.cos(a), cy + r * np.sin(a), 0.0)
                               for a in np.linspace(0, 2 * np.pi, nr, endpoint=False)]])
    used = sorted({v for q in keep for v in q})
    cand = [v for v in used if any(np.linalg.norm(X[v, :2] - (cx, cy)) < r + 2.5 * h for cx, cy, r, _n in holes)]
    cand += list(range(len(X), len(xyz)))
    pts = xyz[cand][:, :2]
    polys = [X[q][:, :2] for q in keep]
    T = []
    for t in Delaunay(pts).simplices:
        cc = pts[t].mean(axis=0)
        if any(np.linalg.norm(cc - (cx, cy)) < r for cx, cy, r, _n in holes) or any(
                MP(p).contains_point(cc) for p in polys if np.linalg.norm(p.mean(axis=0) - cc) < 1.5 * h):
            continue
        T.append([cand[k] for k in t])
    k = len(keep) + len(T)
    return ShellMesh(xyz=xyz, quads=np.asarray(keep), trias=np.asarray(T), wall=np.full(k, 1.0), mid=["M"] * k,
                     part=["P"] * k), firsts


def _patches(quads):
    """Four-sided flat patches (corners counter-clockwise, then n x m quads), shared edges' nodes merged."""
    X, Q, at = [], [], {}
    for A, B, C, D, n, m in quads:
        A, B, C, D = (np.asarray(x, dtype=float) for x in (A, B, C, D))
        ids = {}
        for i in range(n + 1):
            for j in range(m + 1):
                u, v = i / n, j / m
                p = (1 - u) * (1 - v) * A + u * (1 - v) * B + u * v * C + (1 - u) * v * D
                key = (round(p[0], 6), round(p[1], 6))
                if key not in at:
                    at[key] = len(X)
                    X.append((p[0], p[1], 0.0))
                ids[i, j] = at[key]
        Q += [[ids[i, j], ids[i + 1, j], ids[i + 1, j + 1], ids[i, j + 1]] for i in range(n) for j in range(m)]
    return np.asarray(X, dtype=float), Q


def _cut_plate(shape):
    """A flat panel that is not four-sided, of about 3 mm cells, with one 10 mm hole: "L" (an L plate: a concave
    corner), "tri" (three corners), "bevel" (a plate with one corner cut off: five corners). (mesh, a rim node)."""
    if shape == "L":
        X, Q = _patches([((0, 0), (30, 0), (30, 30), (0, 30), 10, 10), ((30, 0), (90, 0), (90, 30), (30, 30), 20, 10),
                         ((0, 30), (30, 30), (30, 60), (0, 60), 10, 10)])
        hole = (62, 15, 5, 16)
    elif shape == "tri":
        A, B, C = np.array([0, 0.0]), np.array([90, 0.0]), np.array([30, 70.0])
        G = (A + B + C) / 3
        X, Q = _patches([(A, (A + B) / 2, G, (A + C) / 2, 12, 12), ((A + B) / 2, B, (B + C) / 2, G, 12, 12),
                         (G, (B + C) / 2, C, (A + C) / 2, 12, 12)])
        hole = (62, 12, 5, 16)
    else:
        X, Q = _patches([((0, 0), (45, 0), (45, 30), (0, 30), 15, 10), ((45, 0), (90, 0), (90, 30), (45, 30), 15, 10),
                         ((0, 30), (45, 30), (45, 60), (0, 60), 15, 10),
                         ((45, 30), (90, 30), (60, 60), (45, 60), 15, 10)])
        hole = (25, 40, 5, 16)
    mesh, (r0,) = _punched(X, Q, [hole], 3.0)
    return mesh, r0


def _washer_check(res, n_holes):
    """The panel's grid with a washer round each hole: all quads; off the panel's edge and the rims, every node has
    four elements round it but the four of each washer's outer ring where the grid's lines meet it at an angle (five
    - a hand-made washer's few)."""
    conn = RT._conn(res.mesh)
    ne = RT._node_elems(conn)
    free = {v for lp in RT._loops(conn, frozenset(range(len(conn)))) for v in lp}
    odd = [v for v in ne if v not in free and len(ne[v]) != 4]
    assert len(res.mesh.trias) == 0, res.note
    assert len(odd) == 4 * n_holes and all(len(ne[v]) == 5 for v in odd), res.note
    return conn, ne, free


def _washer_of(res, c, h=1.0):
    """The washer round the hole whose middle is c: (rim nodes, outer nodes - each on its rim node's radial line -,
    its elements)."""
    conn = RT._conn(res.mesh)
    ne = RT._node_elems(conn)
    X = res.mesh.xyz[:, :2]
    rim = min((lp for lp in RT._loops(conn, frozenset(range(len(conn))))),
              key=lambda lp: float(np.linalg.norm(X[lp] - c, axis=1).mean()))
    washer = {e for v in rim for e in ne[v]}
    out = []
    for v in rim:
        nb = {u for e in ne[v] for u in conn[e]} - set(rim)
        # (the outer node on v's radial line: the one of its elements' nodes joined to v by an edge, off the rim)
        joined = [u for u in nb if any(abs(conn[e].index(u) - conn[e].index(v)) in (1, 3)
                                       for e in ne[v] if u in conn[e])]
        assert len(joined) == 1, joined
        out.append(joined[0])
    return rim, out, washer


def test_one_hole_takes_one_concentric_washer_and_the_rows_bend_to_meet_it():
    c = np.array([12.5, 7.5])
    mesh, (r0,) = _holes_plate(25, 15, [(12.5, 7.5, 1.6, 30)])
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings", {"hole": [r0]})
    assert res.ok and res.frozen_ok and "whole panel" in res.note and "washer of" in res.note, res.note
    assert res.limits_after["past"] <= res.limits_before["past"], res.note
    _washer_check(res, 1)
    X = res.mesh.xyz[:, :2]
    rim, outer, washer = _washer_of(res, c)
    # (ONE ring, an even count from the rim's length at about the panel's size - not the 30 slivers it had)
    assert len(rim) % 2 == 0 and 8 <= len(rim) <= 16 and len(washer) == len(rim), res.note
    # (the washer's outer edge round - a rounded square, |x|^p + |y|^p = R^p squared to the grid - about an element
    # wide, each outer node on its rim node's radial line)
    ro = np.linalg.norm(X[outer] - c, axis=1)
    ri = np.linalg.norm(X[rim] - c, axis=1)
    pe = RT.WASHER_SQUARE
    rs = (np.abs(X[outer] - c) ** pe).sum(axis=1) ** (1 / pe)
    assert rs.std() < 0.01 * rs.mean() and ro.max() < 1.1 * ro.min(), (ro, rs)
    assert 0.6 <= float((ro - ri).min()) and float((ro - ri).max()) <= 1.3, (ro, ri)
    da = np.angle(np.exp(1j * (np.arctan2(*(X[outer] - c).T[::-1]) - np.arctan2(*(X[rim] - c).T[::-1]))))
    assert np.abs(np.degrees(da)).max() < 2.0, da
    # (no box: the nodes just outside the washer are not on the straight grid; beyond the collar - a few cells out -
    # every node stays on the plate's own lines x = i, y = j, unsmoothed)
    near = [v for v in range(len(X)) if v in res.mesh.quads and np.linalg.norm(X[v] - c) < ro.mean() + 1.2
            and v not in outer and v not in rim]
    assert any(np.abs(X[v] - np.round(X[v])).max() > 0.05 for v in near)
    far = [v for v in set(res.mesh.quads.ravel().tolist()) if np.abs(X[v] - c).max() > ro.mean() + 3.6]
    assert far and max(float(np.abs(X[v] - np.round(X[v])).max()) for v in far) < 1e-6


def test_the_users_washer_width_wins():
    c = np.array([12.5, 7.5])
    mesh, (r0,) = _holes_plate(25, 15, [(12.5, 7.5, 1.6, 30)])
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                        {"hole": [r0], "ring_width_mm": 0.5})
    assert res.ok and "whole panel" in res.note and "0.50 mm wide" in res.note, res.note
    rim, outer, _w = _washer_of(res, c)
    X = res.mesh.xyz[:, :2]
    # (as wide as asked where the section lines leave it - the rounded square's narrowest)
    assert abs(float(np.min(np.linalg.norm(X[outer] - c, axis=1) - np.linalg.norm(X[rim] - c, axis=1))) - 0.5) < 0.05


def test_the_washer_count_and_width_follow_the_hole_size():
    # (pi x diameter / cell, even; at least 10 round a bolt hole, 18 round a hole 25 mm or more across)
    assert RT._washer_count(13.0, 4.0) == 12 and RT._washer_count(3.0, 1.0) == 10 and RT._washer_count(8.2, 1.0) == 26
    assert RT._washer_count(28.0, 9.4) == 18 and RT._washer_count(50.0, 8.6) == 20
    # (one ring: a quarter of a bolt hole's diameter - outer diameter 1.5 x the hole's -, a cell round a bigger one,
    # never under 0.6 of a cell; two layers: one to one and a half cells all told, never thin layers by big cells)
    assert RT._washer_width(13.0, 4.0) == 3.25 and RT._washer_width(50.0, 8.6) == 8.6
    assert RT._washer_width(2.0, 4.0) == 0.6 * 4.0
    assert RT._washer_width(13.0, 4.0, 2) == 4.0 and RT._washer_width(50.0, 8.6, 2) == 1.5 * 8.6


def test_a_washer_in_two_even_layers_and_one_where_two_would_be_too_thin():
    c = np.array([12.5, 7.5])
    mesh, (r0,) = _holes_plate(25, 15, [(12.5, 7.5, 1.625, 20)])
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings", {"hole": [r0], "washer_layers": 2})
    assert res.ok and res.frozen_ok and "in 2 even layer(s)" in res.note, res.note
    assert res.limits_after["past"] <= res.limits_before["past"] and len(res.mesh.trias) == 0, res.note
    X = res.mesh.xyz[:, :2]
    rim, mid, washer = _washer_of(res, c)
    rm, ri = np.linalg.norm(X[mid] - c, axis=1), np.linalg.norm(X[rim] - c, axis=1)
    # (the inner layer: even width, on the rim nodes' radial lines; both layers the same count)
    assert rm.std() < 0.02 * rm.mean() and len(rim) % 2 == 0 and len(washer) == len(rim), res.note
    da = np.angle(np.exp(1j * (np.arctan2(*(X[mid] - c).T[::-1]) - np.arctan2(*(X[rim] - c).T[::-1]))))
    assert np.abs(np.degrees(da)).max() < 2.0
    conn = RT._conn(res.mesh)
    ne = RT._node_elems(conn)
    outer_layer = {e for v in mid for e in ne[v]} - washer
    assert len(outer_layer) == len(rim), res.note
    ro = [np.linalg.norm(X[v] - c) for e in outer_layer for v in conn[e] if v not in mid]
    assert abs((np.mean(ro) - rm.mean()) - (rm.mean() - ri.mean())) < 0.05 * (np.mean(ro) - ri.mean())
    # (two layers that would be thinner than 1:3 - 0.2 mm each here: one layer, and the note says so)
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                        {"hole": [r0], "washer_layers": 2, "ring_width_mm": 0.2})
    assert res.ok and "in 1 even layer(s)" in res.note and "one washer layer, not the two asked" in res.note, res.note


def test_close_holes_take_round_washers_where_rounded_squares_fold():
    # (a 160 x 80 plate of about 3 mm cells, its columns and rows a little wider through the 14 mm holes - 25 mm
    # apart -, as a block mesher lays them: the rounded squares fold there - the washers' outer edges round instead,
    # one layer each, nothing refused)
    def ticks(*runs):
        return np.unique(np.concatenate([np.linspace(a, b, n + 1) for a, b, n in runs]))
    xs = ticks((0, 22.67, 7), (22.67, 47.33, 6), (47.33, 72.67, 8), (72.67, 122.33, 12), (122.33, 160, 12))
    ys = ticks((0, 27.67, 8), (27.67, 52.33, 6), (52.33, 80, 8))
    mesh, firsts = _holes_plate(0, 0, [(35, 40, 7, 24), (85, 40, 7, 24), (110, 40, 7, 24)], xs=xs, ys=ys, h=3.4)
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                        {"hole": [firsts[0]], "washer_layers": 1, "panel_only": True})
    assert res.ok and res.frozen_ok and "3 hole(s)" in res.note, res.note
    assert res.note.count("in 1 even layer(s)") == 3 and len(res.mesh.trias) == 0, res.note
    assert "outer edges round" in res.note, res.note


def _shortest_edge(mesh):
    X = mesh.xyz
    return min(float(np.linalg.norm(X[c[k]] - X[c[(k + 1) % len(c)]])) for c in RT._conn(mesh) for k in range(len(c)))


def test_a_washer_near_the_panels_edge_leaves_no_thin_row():
    # (a 16 mm hole 6 mm off the edge of a 120 x 100 plate of 3 mm cells: the washer narrowed on the edge's side so
    # the rows left there keep over half a cell - no sliver row along the edge)
    mesh, (r0,) = _holes_plate(40, 33, [(60, 14, 8, 24)], h=3.0)
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                        {"hole": [r0], "washer_layers": 1, "panel_only": True})
    assert res.ok and res.frozen_ok and len(res.mesh.trias) == 0, res.note
    assert _shortest_edge(res.mesh) >= 0.5 * 3.0, (_shortest_edge(res.mesh), res.note)


def test_washer_layers_per_hole_by_rim_node():
    mesh, (r0, r1) = _holes_plate(40, 15, [(10, 7.5, 1.625, 20), (30, 7.5, 1.625, 20)])
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                        {"hole": [r0], "washer_layers": {str(r1): 2, "default": 1}})
    assert res.ok and res.frozen_ok, res.note
    assert "in 2 even layer(s)" in res.note and "in 1 even layer(s)" in res.note, res.note
    X = res.mesh.xyz[:, :2]
    _rim, mid, _w = _washer_of(res, np.array([30, 7.5]))
    assert np.linalg.norm(X[mid] - (30, 7.5), axis=1).mean() < 1.625 + 1.0     # (the right hole's middle layer)
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                        {"hole": [r0], "washer_layers": {r0: 3}})
    assert not res.ok and "1 or 2" in res.note


@pytest.mark.parametrize("shape,pieces", [("L", 2), ("tri", 3), ("bevel", 1)])
def test_a_panel_not_four_sided_is_cut_into_four_sided_pieces_each_a_grid(shape, pieces):
    # (an L plate cut at its concave corner, a three-cornered plate cut in three from its sides' nodes to one middle
    # point, a five-cornered plate taken as four-sided by the four corners whose opposite sides match: every piece a
    # straight grid, the hole's with its washer, the panel's edge nodes kept, no triangle)
    mesh, r0 = _cut_plate(shape)
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                        {"hole": [r0], "washer_layers": 1, "panel_only": True})
    assert res.ok and res.frozen_ok and len(res.mesh.trias) == 0, res.note
    assert res.limits_after["past"] <= res.limits_before["past"], res.note
    assert (f"cut into {pieces} four-sided pieces" in res.note) if pieces > 1 else ("four-sided," in res.note), res.note
    assert "a washer of" in res.note, res.note
    conn = RT._conn(res.mesh)
    ne = RT._node_elems(conn)
    free = {v for lp in RT._loops(conn, frozenset(range(len(conn)))) for v in lp}
    odd = sorted(len(ne[v]) for v in ne if v not in free and len(ne[v]) != 4)
    # (off the edges only the washer's four meeting nodes (five elements) and a three-way cut's middle point (three))
    assert odd == ([3] if shape == "tri" else []) + [5, 5, 5, 5], (odd, res.note)


def test_panel_only_returns_why_the_panel_grid_was_refused_and_no_zone(monkeypatch):
    mesh, (r0,) = _holes_plate(25, 15, [(12.5, 7.5, 1.6, 30)])
    monkeypatch.setattr(RT, "PANEL_MAX", 10)                       # (the panel refused: too big for the grid route)
    called = []
    monkeypatch.setattr(RT, "_hole_rings_local", lambda *a, **k: called.append(1))
    # (sub_panel off: the hole's own area of the panel is not tried either)
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                        {"hole": [r0], "panel_only": True, "sub_panel": False})
    assert not res.ok and "refused" in res.note and "larger than" in res.note and not called, res.note
    assert np.array_equal(res.mesh.xyz, mesh.xyz) and len(res.mesh.trias) == len(mesh.trias)


def test_a_tube_wall_lies_flat_as_the_ring_its_ends_bound_and_keeps_its_cells_square():
    R, L, na, nz = 10.0, 20.0, 36, 10
    X = np.asarray([(R * np.cos(2 * np.pi * i / na), R * np.sin(2 * np.pi * i / na), L * j / nz)
                    for j in range(nz + 1) for i in range(na)], dtype=float)
    Q = [[j * na + i, j * na + (i + 1) % na, (j + 1) * na + (i + 1) % na, (j + 1) * na + i]
         for j in range(nz) for i in range(na)]
    conn = [list(q) for q in Q]
    reg = frozenset(range(len(conn)))
    loops = RT._loops(conn, reg)
    uv = RT._tube_uv(X, conn, reg, loops)
    assert uv is not None and len(loops) == 2
    rr = sorted(float(np.mean([np.linalg.norm(uv[v]) for v in lp])) for lp in loops)
    assert abs(rr[1] / rr[0] - np.exp(L / R)) < 0.05 * np.exp(L / R)
    # (conformal: every flat cell's corners near square, as on the tube)
    P = np.asarray([[uv[v] for v in q] for q in conn])
    assert RT._quad_worst(P) < 6.0                    # (half a 10 degree step: straight chords of the ring)
    # (a flat plate is no tube)
    Xp = X.copy()
    Xp[:, 2] = 0.0
    Xp[:, :2] = np.asarray([(i, j) for j in range(nz + 1) for i in range(na)], dtype=float)
    assert RT._tube_uv(Xp, conn, reg, loops) is None


def test_every_hole_of_the_panel_gets_its_washer_on_the_same_grid():
    mesh, firsts = _holes_plate(25, 15, [(5.5, 7.5, 1.2, 20), (12.5, 7.0, 0.8, 14), (19.5, 8.5, 2.0, 36)])
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings", {"hole": [firsts[1]]})
    assert res.ok and res.frozen_ok and "3 hole(s)" in res.note and res.note.count("washer of") == 3, res.note
    _washer_check(res, 3)


def test_a_box_takes_the_panels_size_and_four_corners_are_found():
    assert RT._box_cells(1.3, 1.0) == 2                 # (a hand-made washer: 8 on the rim, a 2 x 2 box)
    assert RT._box_cells(5.0, 1.0) in (6, 7)
    assert RT._box_cells(0.4, 1.0) == 1
    sq = np.asarray([(x, 0.0) for x in range(10)] + [(10.0, y) for y in range(6)] + [(x, 6.0) for x in range(10, 0, -1)]
                    + [(0.0, y) for y in range(6, 0, -1)], dtype=float)
    cs = RT._panel_corners(sq)
    assert cs is not None and [tuple(sq[k]) for k in cs] == [(0, 0), (10, 0), (10, 6), (0, 6)]
    ell = np.asarray([(x, 0.0) for x in range(10)] + [(10.0, y) for y in range(3)] + [(x, 3.0) for x in range(10, 4, -1)]
                     + [(5.0, y) for y in range(3, 6)] + [(x, 6.0) for x in range(5, 0, -1)]
                     + [(0.0, y) for y in range(6, 0, -1)], dtype=float)
    assert RT._panel_corners(ell) is None                # (an L: not four-sided)


def test_a_round_panel_runs_round_its_middle_hole():
    a = np.linspace(0, 2 * np.pi, 40, endpoint=False)
    O = np.column_stack([10 * np.cos(a), 10 * np.sin(a)])
    uv = {i: np.array([4 * np.cos(t), 4 * np.sin(t)]) for i, t in enumerate(a[::2])}
    uv |= {100 + i: np.array([7 + 0.8 * np.cos(t), 0.8 * np.sin(t)]) for i, t in enumerate(a[::5])}
    hub, bolt = list(range(20)), [100 + i for i in range(8)]
    assert RT._panel_corners(O) is None
    assert RT._panel_hub(O, [bolt, hub], uv) is hub         # (the big loop round the middle, not a bolt hole)
    assert RT._panel_hub(O, [bolt], uv) is None             # (no loop round the middle: no ring panel)


def _tri_panel(edge, inner, holes, h, kept=()):
    """A flat panel of triangles: its edge (closed list of (x, y)), points inside it about h apart, round holes (cx, cy,
    r, rim nodes) cut out and kept loops (cx, cy, r, nodes: a circle of nodes with the panel's triangles round it, none
    inside) - (mesh, first rim node of each hole, first node of each kept loop)."""
    from matplotlib.path import Path as MP
    from scipy.spatial import Delaunay
    E = np.asarray(edge, dtype=float)
    lo, hi = E.min(axis=0), E.max(axis=0)
    rnd = list(holes) + list(kept)
    P = [tuple(p) for p in E]
    for x in np.arange(lo[0] + h, hi[0], h):
        for y in np.arange(lo[1] + h, hi[1], h):
            if MP(E).contains_point((x, y)) and min(np.linalg.norm(E - (x, y), axis=1)) > 0.6 * h and all(
                    np.hypot(x - cx, y - cy) > r + 0.6 * h for cx, cy, r, _n in rnd):
                P.append((x, y))
    firsts = []
    for cx, cy, r, nr in rnd:
        firsts.append(len(P))
        P += [(cx + r * np.cos(a), cy + r * np.sin(a)) for a in np.linspace(0, 2 * np.pi, nr, endpoint=False)]
    P = np.asarray(P)
    T = [t for t in Delaunay(P).simplices if MP(E).contains_point(P[t].mean(axis=0))
         and all(np.hypot(*(P[t].mean(axis=0) - (cx, cy))) > r for cx, cy, r, _n in rnd)]
    X = np.column_stack([P, np.zeros(len(P))])
    k = len(T)
    return (ShellMesh(xyz=X, quads=np.zeros((0, 4), dtype=int), trias=np.asarray(T), wall=np.full(k, 1.0),
                      mid=["M"] * k, part=["P"] * k), firsts[:len(holes)], firsts[len(holes):])


def test_a_count_change_one_row_cannot_take_is_spread_over_the_grids_nearest_rows():
    # (a 60 x 30 panel, its bottom edge 30 cells, its top 10: 3 to 1, more than one row of 2:1 cells takes)
    edge = ([(x, 0.0) for x in np.linspace(0, 60, 31)[:-1]] + [(60.0, y) for y in np.linspace(0, 30, 11)[:-1]]
            + [(x, 30.0) for x in np.linspace(60, 0, 11)[:-1]] + [(0.0, y) for y in np.linspace(30, 0, 11)[:-1]])
    mesh, (r0,), _k = _tri_panel(edge, None, [(30.0, 9.0, 3.0, 12)], 2.5)
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                        {"hole": [r0], "washer_layers": 1, "panel_only": True})
    assert res.ok and res.frozen_ok and len(res.mesh.trias) == 0, res.note
    assert "a washer of" in res.note and res.limits_after["past"] == 0, res.note
    # (no node off the edges with more than five elements: the 2:1 cells spread, never side by side in a ring)
    conn = RT._conn(res.mesh)
    ne = RT._node_elems(conn)
    assert max(len(v) for v in ne.values()) <= 5, res.note


def test_a_ring_panel_round_a_bore_is_cut_from_the_bore_out_to_its_corners_like_an_o_grid():
    # (a 60 mm square panel, a corner bevelled off, round a 30 mm bore (a loop kept as it is), a 5 mm hole between
    # the bore and the bottom edge: four pieces, each cut from the bore out to the edge, each a grid - the hole's with
    # its washer -, the bore's nodes kept)
    edge = ([(x, 0.0) for x in np.linspace(0, 60, 21)[:-1]] + [(60.0, y) for y in np.linspace(0, 45, 16)[:-1]]
            + [(60.0 - 3.0 * t, 45.0 + 3.0 * t) for t in range(5)]
            + [(x, 60.0) for x in np.linspace(45, 0, 16)[:-1]] + [(0.0, y) for y in np.linspace(60, 0, 21)[:-1]])
    mesh, (r0,), (rb,) = _tri_panel(edge, None, [(30.0, 7.0, 2.5, 12)], 3.0, kept=[(30.0, 32.0, 15.0, 80)])
    bore = sorted(range(rb, rb + 80))
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                        {"hole": [r0], "washer_layers": 1, "panel_only": True})
    # (the bevel's piece takes an odd count change: its one triangle)
    assert res.ok and res.frozen_ok and len(res.mesh.trias) <= 1, res.note
    assert "cut into 4 four-sided pieces" in res.note and res.note.count("a washer of") == 1, res.note
    assert all(np.min(np.linalg.norm(res.mesh.xyz - mesh.xyz[v], axis=1)) < 1e-9 for v in bore)


class _TangentFaces(RT.PlaneSurface):
    """A flat mid-surface of two faces meeting tangent at x = 30 (a smooth face line)."""

    def faces_at(self, P):
        return (np.atleast_2d(P)[:, 0] > 30.0).astype(np.int64)


def test_a_rim_crossed_by_a_smooth_face_line_takes_one_washer_across_both_faces():
    edge = ([(x, 0.0) for x in np.linspace(0, 60, 21)[:-1]] + [(60.0, y) for y in np.linspace(0, 30, 11)[:-1]]
            + [(x, 30.0) for x in np.linspace(60, 0, 21)[:-1]] + [(0.0, y) for y in np.linspace(30, 0, 11)[:-1]])
    mesh, (r0,), _k = _tri_panel(edge, None, [(30.0, 15.0, 3.0, 12)], 3.0)
    res = RT.apply_tool(mesh, _TangentFaces((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                        {"hole": [r0], "washer_layers": 1, "panel_only": True})
    assert res.ok and res.frozen_ok and len(res.mesh.trias) == 0, res.note
    assert res.note.count("a washer of") == 1, res.note


def _two_density_plate():
    """A 24 x 21 mm plate: 8 columns of quads below (y 0 to 6), 10 above (y 15 to 21), the band between - round a
    4 mm hole in its middle - filled with triangles (a free-meshed start). (mesh, a rim node)."""
    from scipy.spatial import Delaunay
    Xb, Qb = _patches([((0, 0), (24, 0), (24, 6), (0, 6), 8, 2)])
    Xt, Qt = _patches([((0, 15), (24, 15), (24, 21), (0, 21), 10, 2)])
    Q = Qb + [[v + len(Xb) for v in q] for q in Qt]
    side = [(x, y, 0.0) for x in (0.0, 24.0) for y in (9.0, 12.0)]
    rim = [(12 + 2 * np.cos(a), 10.5 + 2 * np.sin(a), 0.0) for a in np.linspace(0, 2 * np.pi, 12, endpoint=False)]
    r0 = len(Xb) + len(Xt) + len(side)
    X = np.vstack([Xb, Xt, side, rim])
    band = [v for v in range(len(X)) if 6 - 1e-6 <= X[v, 1] <= 15 + 1e-6]
    T = [[band[k] for k in t] for t in Delaunay(X[band][:, :2]).simplices if not all(band[k] >= r0 for k in t)]
    k = len(Q) + len(T)
    return ShellMesh(xyz=X, quads=np.asarray(Q), trias=np.asarray(T), wall=np.full(k, 1.0), mid=["M"] * k,
                     part=["P"] * k), r0


def test_a_holes_own_area_is_laid_when_the_whole_panel_cannot_be(monkeypatch):
    # (the whole panel refused - here: too large -, the hole's own four-sided area of it, bounded by the panel's
    # mesh lines, takes the same grid and one washer; the rest of the panel stays)
    monkeypatch.setattr(RT, "PANEL_MAX", 10)
    c = np.array([12.5, 7.5])
    mesh, (r0,) = _holes_plate(25, 15, [(12.5, 7.5, 1.6, 30)])
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                        {"hole": [r0], "panel_only": True})
    assert res.ok and res.frozen_ok and "own four-sided area" in res.note and "washer of" in res.note, res.note
    assert res.limits_after["past"] <= res.limits_before["past"], res.note
    _washer_check(res, 1)
    rim, outer, washer = _washer_of(res, c)
    assert 8 <= len(rim) <= 16 and len(washer) == len(rim), res.note
    # (only the area round the hole is laid again: the plate's far corners keep their elements)
    assert len(res.touched) < 0.6 * res.mesh.n_elements, (len(res.touched), res.mesh.n_elements)


def test_an_area_whose_facing_sides_differ_in_count_takes_the_difference_at_its_washer(monkeypatch):
    # (8 columns below the hole, 10 above: the two more lines end on the washer - no count-change row, no knot
    # but the washer's own four)
    monkeypatch.setattr(RT, "PANEL_MAX", 10)
    c = np.array([12.0, 10.5])
    mesh, r0 = _two_density_plate()
    res = RT.apply_tool(mesh, RT.PlaneSurface((0, 0, 0), (0, 0, 1)), "set_hole_rings",
                        {"hole": [r0], "panel_only": True})
    assert res.ok and res.frozen_ok and "own four-sided area" in res.note, res.note
    assert "no count-change row" in res.note and "washer of" in res.note, res.note
    assert res.limits_after["past"] <= res.limits_before["past"], res.note
    _washer_check(res, 1)
    X = res.mesh.xyz[:, :2]
    rim, outer, washer = _washer_of(res, c)
    assert 8 <= len(rim) <= 14 and len(washer) == len(rim), res.note
    # (ONE ring: its outer nodes on a circle, evenly spaced, each on its rim node's radial line)
    ro = np.linalg.norm(X[outer] - c, axis=1)
    assert ro.std() < 0.02 * ro.mean(), ro
    da = np.angle(np.exp(1j * (np.arctan2(*(X[outer] - c).T[::-1]) - np.arctan2(*(X[rim] - c).T[::-1]))))
    assert np.abs(np.degrees(da)).max() < 3.0, da


def _knotted(mesh, at):
    """The four quads round the node nearest `at` laid again badly: the same eight edge nodes, eight knots (four
    nodes with three elements, four with five) where there were none."""
    conn = RT._conn(mesh)
    ne = RT._node_elems(conn)
    v = int(np.argmin(np.linalg.norm(mesh.xyz[:, :2] - np.asarray(at), axis=1)))
    es = frozenset(ne[v])
    lp = RT._loops(conn, es)[0]
    assert len(es) == 4 and len(lp) == 8
    k0 = next(i for i, u in enumerate(lp) if sum(1 for e in es if u in conn[e]) == 1)
    lp = lp[k0:] + lp[:k0]                              # (corner, side, corner, side ...)
    X, n0 = mesh.xyz, len(mesh.xyz)
    new = np.asarray([0.5 * (X[lp[2 * k]] + X[v]) for k in range(4)] + [X[v]])
    quads = []
    for k in range(4):
        quads.append([lp[2 * k - 1], lp[2 * k], lp[2 * k + 1], n0 + k])
        quads.append([n0 + 4, n0 + k, lp[2 * k + 1], n0 + (k + 1) % 4])
    return RT._consistent(RT._rebuild(mesh, es, new, quads, [])[0])


def _odd_nodes(mesh):
    conn = RT._conn(mesh)
    ne = RT._node_elems(conn)
    free = {v for lp in RT._loops(conn, frozenset(range(len(conn)))) for v in lp}
    return [v for v in ne if v not in free and len(ne[v]) != 4]


def test_knots_beside_a_holes_ring_are_boxed_off_and_laid_in_rows_the_ring_kept():
    # (a washer in a grid, then eight knots put in three cells off it: the ring stays as it stands, the knots are
    # cut out in a four-sided box along the mesh's own lines and the box laid again as plain rows - the washer's
    # own four knots are all that is left)
    cad = RT.PlaneSurface((0, 0, 0), (0, 0, 1))
    mesh, r0 = _holes_plate(25, 15, [(12.5, 7.5, 1.6, 30)])
    res = RT.apply_tool(mesh, cad, "set_hole_rings", {"hole": [r0[0]]})
    _washer_check(res, 1)
    c = np.array([12.5, 7.5])
    rim, outer, _w = _washer_of(res, c)
    ring_at = sorted(map(tuple, np.round(res.mesh.xyz[list(rim) + list(outer)], 6).tolist()))
    bad = _knotted(res.mesh, (17.0, 8.0))
    assert len(_odd_nodes(bad)) == 12
    rim_b = RT._hole_loop(bad, [int(np.argmin(np.linalg.norm(bad.xyz - res.mesh.xyz[rim[0]], axis=1)))])
    got = RT._rows_beside(bad, cad, rim_b, {})
    assert isinstance(got, RT.ToolResult) and got.ok and "ring kept" in got.note, got
    assert len(got.mesh.trias) == 0 and len(_odd_nodes(got.mesh)) == 4, got.note
    rim2, outer2, _w = _washer_of(got, c)
    assert sorted(map(tuple, np.round(got.mesh.xyz[list(rim2) + list(outer2)], 6).tolist())) == ring_at
    # (through the tool: the whole panel's grid is tried first, and lays here too)
    res2 = RT.apply_tool(bad, cad, "set_hole_rings", {"hole": [rim_b[0]], "panel": False})
    assert res2.ok or "ring" in res2.note, res2.note


def test_a_hole_with_no_clean_area_still_gets_a_concentric_washer_and_never_a_squared_ring(monkeypatch):
    # (the washer cannot take the count difference here - SPLIT_MAX 0 -: a washer is laid only where it comes out
    # concentric; with the own-area route off the hole is left as it is rather than set in a square of rows)
    monkeypatch.setattr(RT, "PANEL_MAX", 10)
    monkeypatch.setattr(RT, "SPLIT_MAX", 0)
    c = np.array([12.0, 10.5])
    mesh, r0 = _two_density_plate()
    cad = RT.PlaneSurface((0, 0, 0), (0, 0, 1))
    res = RT.apply_tool(mesh, cad, "set_hole_rings", {"hole": [r0]})
    assert "O-grid" not in res.note and "four-sided loop of the panel's own mesh lines" not in res.note, res.note
    if res.ok and "own four-sided area" in res.note:
        assert res.frozen_ok and res.limits_after["past"] <= res.limits_before["past"], res.note
        X = res.mesh.xyz[:, :2]
        rim, outer, washer = _washer_of(res, c)
        assert len(washer) == len(rim), res.note
        wo = np.linalg.norm(X[outer] - c, axis=1) - 2.0
        assert wo.max() - wo.min() < 0.45 * wo.mean(), wo
    res = RT.apply_tool(mesh, cad, "set_hole_rings", {"hole": [r0], "sub_panel": False})
    assert "O-grid" not in res.note and "four-sided loop of the panel's own mesh lines" not in res.note, res.note
