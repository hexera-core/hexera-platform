"""CLEAN-1 / AILOOP-15: the clean layout tools keep the region tools' contract, and the keep step measures
before and after on the same cells."""
from __future__ import annotations

import math
import re
from types import SimpleNamespace

import numpy as np
import pytest
from tests.unit.engines.test_shell_ai_find import grid
from tests.unit.engines.test_shell_region_tools import _plate

from meshpipeline.engines import shell_ai_find as F
from meshpipeline.engines import shell_ai_loop as L
from meshpipeline.engines.gmsh import shell_region_tools as RT
from meshpipeline.engines.shell_mesh import ShellMesh

FLAT = RT.PlaneSurface((0, 0, 0), (0, 0, 1))


def _mesh(xyz, quads, trias) -> ShellMesh:
    k = len(quads) + len(trias)
    return ShellMesh(xyz=np.asarray(xyz, dtype=float), quads=np.asarray(quads, dtype=np.int64).reshape(-1, 4),
                     trias=np.asarray(trias, dtype=np.int64).reshape(-1, 3), wall=np.full(k, 2.0),
                     mid=["Mid_1"] * k, part=["Part_1"] * k, groups={"all": np.arange(k)})


def _l_plate(n=16, cut=8) -> ShellMesh:
    """An L-shaped plate of 1 mm cells (n x n less its top right cut x cut corner), every cell cut into two
    triangles turned at random: a face that is not four-sided, paved."""
    rng = np.random.default_rng(3)
    xyz = [(i, j, 0.0) for j in range(n + 1) for i in range(n + 1)]

    def v(i, j):
        return j * (n + 1) + i
    trias = []
    for j in range(n):
        for i in range(n):
            if i >= n - cut and j >= n - cut:
                continue
            q = [v(i, j), v(i + 1, j), v(i + 1, j + 1), v(i, j + 1)]
            trias += [[q[0], q[1], q[2]], [q[0], q[2], q[3]]] if rng.random() < 0.5 else \
                     [[q[0], q[1], q[3]], [q[1], q[2], q[3]]]
    used = sorted({x for t in trias for x in t})
    at = {o: k for k, o in enumerate(used)}
    return _mesh([xyz[u] for u in used], [], [[at[x] for x in t] for t in trias])


def _edge_points(mesh: ShellMesh) -> list[tuple]:
    loops = RT.region_boundary(mesh, list(range(mesh.n_elements)))
    return sorted(tuple(np.round(mesh.xyz[v], 6)) for lp in loops for v in lp.nodes)


def _corner_deg(mesh: ShellMesh) -> float:
    """the smallest corner of any quad"""
    worst = 180.0
    for q in mesh.quads:
        P = mesh.xyz[q]
        for k in range(4):
            a, b = P[k - 1] - P[k], P[(k + 1) % 4] - P[k]
            c = float(a @ b) / max(float(np.linalg.norm(a) * np.linalg.norm(b)), 1e-30)
            worst = min(worst, math.degrees(math.acos(max(-1.0, min(1.0, c)))))
    return worst


# ------------------------------------------------------------------------------------------------ the menu
def test_the_three_tools_are_on_the_menu_with_when_to_use():
    for name in ("face_rows_lattice", "area_rows_lattice", "join_triangle_pairs"):
        assert RT.REGION_TOOLS[name]["description"] and "region" in RT.REGION_TOOLS[name]["args"]
        assert L.USE_WHEN[name]
    assert RT.REGION_TOOLS["face_rows_lattice"].get("whole_panel") and RT.REGION_TOOLS["face_rows_lattice"].get("own_face")
    assert not RT.REGION_TOOLS["area_rows_lattice"].get("whole_panel")


# ------------------------------------------------------------------------------------------------ triangle pairs
def test_two_triangles_three_cells_apart_are_joined_and_no_node_moves():
    mesh = _plate(tri_block=((0, 0), (0, 0)))

    def n(i, j):
        return j * 11 + i
    row = {tuple(sorted([n(i, 2), n(i + 1, 2), n(i + 1, 3), n(i, 3)])) for i in (3, 4, 5)}
    quads = [list(q) for q in mesh.quads if tuple(sorted(q)) not in row]
    # (the three cells of the row laid slanted: a triangle, two slanted quads, a triangle)
    quads += [[n(4, 2), n(5, 2), n(4, 3), n(3, 3)], [n(5, 2), n(6, 2), n(5, 3), n(4, 3)]]
    trias = [[n(3, 2), n(4, 2), n(3, 3)], [n(6, 2), n(6, 3), n(5, 3)]]
    bad = _mesh(mesh.xyz, quads, trias)
    reg = [e for e, c in enumerate(RT._conn(bad)) if 2.0 < bad.xyz[c].mean(axis=0)[1] < 3.0]
    res = RT.apply_tool(bad, FLAT, "join_triangle_pairs", {"region": reg})
    assert res.ok and res.frozen_ok, res.note
    assert res.after == {"quads": 60, "trias": 0}
    assert np.array_equal(res.mesh.xyz, bad.xyz)                # (no node moved, none made)
    assert _corner_deg(res.mesh) > 89.0                         # (the row is square cells again)
    assert len(bad.trias) == 2                                  # (the input is never changed)


def test_one_triangle_alone_is_refused_in_words():
    res = RT.apply_tool(_plate(), FLAT, "join_triangle_pairs", {"region": [0, 1, 2]})
    assert not res.ok and "fewer than two triangles" in res.note


# ------------------------------------------------------------------------------------------------ the pieces
def test_a_slot_gets_one_ring_of_even_width_and_a_square_cut_out_none():
    from meshpipeline.engines.gmsh import shell_clean_tools as CT

    th = np.linspace(-math.pi / 2, math.pi / 2, 7)
    right = np.c_[4.0 + np.cos(th), np.sin(th)]
    slot = np.vstack([np.c_[np.linspace(-4, 4, 9)[:-1], -np.ones(8)], right,
                      np.c_[np.linspace(4, -4, 9)[1:-1], np.ones(7)], np.c_[-4.0 - np.cos(th), -np.sin(th)][:-1]])
    outline = np.array([[-20.0, -20.0], [20.0, -20.0], [20.0, 20.0], [-20.0, 20.0]])
    got = CT._even_ring(slot, [outline], 1.0)
    assert got is not None
    order, outer = got
    rim = slot[order]
    width = np.linalg.norm(outer - rim, axis=1)
    assert len(outer) == len(slot) and float(np.ptp(width)) < 1e-9 and 0.6 <= float(width[0]) <= 1.0
    # (even all round: no point of the ring nearer the slot than the width, give or take the facets)
    near = np.linalg.norm(outer[:, None, :] - rim[None, :, :], axis=2).min(axis=1)
    assert float(near.min()) > 0.9 * float(width[0])
    square = np.array([(x, -2.0) for x in range(-2, 2)] + [(2.0, y) for y in range(-2, 2)]
                      + [(x, 2.0) for x in range(2, -2, -1)] + [(-2.0, y) for y in range(2, -2, -1)], dtype=float)
    assert CT._even_ring(square, [outline], 1.0) is None        # (a sharp corner: no ring pushed straight out)
    assert CT._even_ring(slot, [slot + (0.0, 2.3)], 1.0) is None  # (no room beside a neighbour: no ring)


def test_a_made_ring_too_near_another_line_is_told():
    from meshpipeline.engines.gmsh import shell_clean_tools as CT

    th = 2.0 * math.pi * np.arange(12) / 12
    ring = np.c_[np.cos(th), np.sin(th)]
    outline = np.array([[-9.0, -9.0], [9.0, -9.0], [9.0, 9.0], [-9.0, 9.0]])
    assert CT._too_near([outline, ring, ring + (4.0, 0.0)], [1, 2], 1.0) is None
    assert CT._too_near([outline, ring, ring + (2.2, 0.0)], [1, 2], 1.0) == 1      # (0.2 apart: under 0.3 cells)
    assert CT._too_near([outline, ring, ring + (1.0, 0.0)], [2], 1.0) == 2         # (they cross)
    assert CT._too_near([outline, ring + (8.5, 0.0)], [1], 1.0) == 1               # (across the outline)


def test_a_circle_is_fitted_and_a_flat_stand_in_says_nothing_is_round():
    from meshpipeline.engines.gmsh import shell_clean_tools as CT

    th = 2.0 * math.pi * np.arange(5) / 5
    c, r, stray = CT._circle(np.c_[3.0 + 2.0 * np.cos(th), -1.0 + 2.0 * np.sin(th)])
    assert np.allclose(c, (3.0, -1.0)) and abs(r - 2.0) < 1e-9 and stray < 1e-9
    # (no CAD model to ask: a hole is never called round on the mesh's word alone)
    assert not CT._round_on_cad(FLAT, np.zeros(3), 1.0, np.array([1.0, 0, 0]), np.array([0, 1.0, 0]))
    assert not CT._round_on_cad(None, np.zeros(3), 1.0, np.array([1.0, 0, 0]), np.array([0, 1.0, 0]))


# ------------------------------------------------------------------------------------------------ whole faces
def test_a_paved_l_shaped_face_is_relaid_as_rows_and_lattice_with_its_edge_kept():
    pytest.importorskip("gmsh")
    mesh = _l_plate(28, 12)
    res = RT.apply_tool(mesh, FLAT, "face_rows_lattice", {"region": list(range(0, mesh.n_elements, 7))})
    assert res.ok and res.frozen_ok, res.note
    assert res.before == {"quads": 0, "trias": 1280}
    assert res.after["trias"] <= 4 and res.after["quads"] >= 400
    lattice = re.search(r"(\d+) square lattice cells in the middle", res.note)
    assert lattice and int(lattice.group(1)) >= 50               # (a real lattice in the middle, not all paved)
    assert _edge_points(res.mesh) == _edge_points(mesh)          # (the outline node for node)
    assert float(np.abs(res.mesh.xyz[:, 2]).max()) < 1e-9 and res.on_cad_gap_mm < 1e-6
    assert _corner_deg(res.mesh) > 30.0
    assert len(mesh.trias) == 1280                               # (the input is never changed)
    area = sum(0.5 * abs(float(np.cross(res.mesh.xyz[q[2]] - res.mesh.xyz[q[0]],
                                        res.mesh.xyz[q[3]] - res.mesh.xyz[q[1]])[2])) for q in res.mesh.quads)
    area += sum(0.5 * abs(float(np.cross(res.mesh.xyz[t[1]] - res.mesh.xyz[t[0]],
                                         res.mesh.xyz[t[2]] - res.mesh.xyz[t[0]])[2])) for t in res.mesh.trias)
    assert abs(area - (28 * 28 - 12 * 12)) < 1e-6                 # (the face is covered once, no more and no less)


def test_the_area_tool_relays_only_the_picked_patch():
    pytest.importorskip("gmsh")
    mesh = _plate(nx=16, ny=14, tri_block=((3, 13), (3, 11)))
    patch = list(range(len(mesh.quads), mesh.n_elements))
    res = RT.apply_tool(mesh, FLAT, "area_rows_lattice", {"region": patch})
    assert res.ok and res.frozen_ok, res.note
    assert res.after["trias"] <= 2
    def cells(m, conn):
        return {tuple(sorted(tuple(np.round(p, 6)) for p in m.xyz[c])) for c in conn}
    assert cells(mesh, mesh.quads) <= cells(res.mesh, res.mesh.quads)       # (every cell outside the patch as it was)


def test_a_small_or_empty_pick_is_refused_in_words_and_nothing_raises():
    mesh = _plate()
    for name in ("face_rows_lattice", "area_rows_lattice"):
        small = RT.apply_tool(mesh, None, name, {"region": [0, 1, 2]})
        assert not small.ok and small.mesh is mesh and "too small" in small.note
        junk = RT.apply_tool(mesh, None, name, {"region": [0, 1], "hole": "junk"})
        assert not junk.ok and junk.mesh is mesh


def test_a_round_hole_the_first_mesh_squashed_is_built_round_again(tmp_path):
    gmsh = pytest.importorskip("gmsh")
    if not gmsh.isInitialized():
        gmsh.initialize(["-noenv"], readConfigFiles=False)
    # (gmsh's options are one set for the whole process: every one touched here is put back)
    names = ("General.Terminal", "Mesh.Algorithm", "Mesh.MeshSizeMin", "Mesh.MeshSizeMax")
    was = {k: gmsh.option.getNumber(k) for k in names}
    current = gmsh.model.getCurrent() if gmsh.model.list() else None
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("clean_tools_plate")
    try:
        plate = gmsh.model.occ.addRectangle(0, 0, 0, 30, 20)
        hole = gmsh.model.occ.addDisk(15, 10, 0, 1.2, 1.2)
        gmsh.model.occ.cut([(2, plate)], [(2, hole)])
        gmsh.model.occ.synchronize()
        gmsh.write(str(tmp_path / "midsurface.brep"))
        # (the first mesh: triangles, and the hole's rim cut into only four pieces - a square in the mesh)
        for _d, c in gmsh.model.getEntities(1):
            round_ = gmsh.model.getType(1, c) in ("Circle", "Ellipse")
            gmsh.model.mesh.setTransfiniteCurve(c, 5 if round_ else int(round(gmsh.model.occ.getMass(1, c))) + 1)
        gmsh.option.setNumber("Mesh.Algorithm", 6)
        gmsh.option.setNumber("Mesh.MeshSizeMin", 1.0)
        gmsh.option.setNumber("Mesh.MeshSizeMax", 1.0)
        gmsh.model.mesh.generate(2)
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        at = {int(t): k for k, t in enumerate(tags)}
        tri = np.asarray(gmsh.model.mesh.getElementsByType(2)[1], dtype=np.int64).reshape(-1, 3)
        mesh = _mesh(np.asarray(xyz).reshape(-1, 3), [], [[at[int(v)] for v in t] for t in tri])
    finally:
        gmsh.model.remove()
        for k, v in was.items():
            gmsh.option.setNumber(k, v)
        if current:
            gmsh.model.setCurrent(current)
    cad = RT.MidSurface(tmp_path / "midsurface.brep")
    rim0 = [lp for lp in RT.region_boundary(mesh, list(range(mesh.n_elements))) if not lp.outer]
    assert len(rim0) == 1 and len(rim0[0].nodes) == 4            # (the squashed hole)
    res = RT.apply_tool(mesh, cad, "face_rows_lattice", {"region": list(range(0, mesh.n_elements, 5))})
    assert res.ok and res.frozen_ok, res.note
    assert "1 round hole(s) in one concentric washer" in res.note
    rim = [lp for lp in RT.region_boundary(res.mesh, list(range(res.mesh.n_elements))) if not lp.outer]
    assert len(rim) == 1 and len(rim[0].nodes) >= 6
    R = np.linalg.norm(res.mesh.xyz[rim[0].nodes][:, :2] - (15.0, 10.0), axis=1)
    assert float(np.abs(R - 1.2).max()) < 0.02                   # (every rim node on the CAD's own circle)
    assert res.after["trias"] <= 6 and res.after["trias"] < res.before["trias"] // 20
    f = F.find(res.mesh, cad=cad)
    assert f.summary["holes_without_rings"] == [] and len(f.holes) == 1 and f.holes[0].rings == 1


# ------------------------------------------------------------------------------------------------ the keep step
def test_replaced_names_the_old_cells_the_new_mesh_no_longer_has():
    bad, clean = grid(split={(4, 4), (4, 5)}), grid()
    gone = L._replaced(bad, clean)
    assert gone == list(range(len(bad.quads), bad.n_elements)) and len(gone) == 4
    assert L._replaced(bad, bad) == []


def _bent(tri_block) -> ShellMesh:
    """the 10 x 6 plate with a flange two cells high standing on its x = 10 edge (a 90 degree bend)"""
    m = _plate(tri_block=tri_block)
    xyz = list(map(tuple, m.xyz))
    up = {}
    for k in (1, 2):
        for j in range(7):
            up[(k, j)] = len(xyz)
            xyz.append((10.0, float(j), float(k)))

    def n(k, j):
        return j * 11 + 10 if k == 0 else up[(k, j)]
    flange = [[n(k, j), n(k, j + 1), n(k + 1, j + 1), n(k + 1, j)] for k in (0, 1) for j in range(6)]
    return _mesh(xyz, [list(q) for q in m.quads] + flange, [list(t) for t in m.trias])


def test_a_whole_face_edit_beside_a_bend_is_measured_like_for_like():
    old, new = _bent(((3, 10), (0, 6))), _bent(((0, 0), (0, 0)))
    f_old, f_new = F.find(old), F.find(new)
    C_new = F.element_geometry(new, F.conn_of(new))[0]
    touched = [e for e in range(new.n_elements) if C_new[e][0] > 3.0 and C_new[e][2] < 1e-9]
    C_old = F.element_geometry(old, F.conn_of(old))[0]
    marked = [e for e in range(len(old.quads), old.n_elements) if C_old[e][0] < 6.0]     # (what the model marked)
    assert 0 < len(marked) < len(old.trias)
    res = SimpleNamespace(ok=True, frozen_ok=True, touched=touched, note="", mesh=new)
    chk = L.check_edit(old=old, new=new, cad=None, res=res, f_old=f_old, f_new=f_new, area_old=marked,
                       settings=L.LoopSettings(), median_size=1.0, validity_old=L._validity(old))
    assert chk.ok, chk.why
    # (the bend at the face's own edge was there before too; before counts every cell the edit replaced)
    assert chk.numbers["crease_before_deg"] == chk.numbers["crease_after_deg"] == 90.0
    assert chk.numbers["area_before"]["elements"] >= len(old.trias)
    assert chk.numbers["area_before"]["triangles"] == len(old.trias) and chk.numbers["area_after"]["triangles"] == 0


def test_an_edit_that_makes_the_cells_it_replaced_worse_is_still_undone():
    old, new = _bent(((0, 0), (0, 0))), _bent(((3, 10), (0, 6)))
    C_new = F.element_geometry(new, F.conn_of(new))[0]
    touched = [e for e in range(new.n_elements) if C_new[e][0] > 3.0 and C_new[e][2] < 1e-9]
    res = SimpleNamespace(ok=True, frozen_ok=True, touched=touched, note="", mesh=new)
    chk = L.check_edit(old=old, new=new, cad=None, res=res, f_old=F.find(old), f_new=F.find(new), area_old=[30, 31],
                       settings=L.LoopSettings(), median_size=1.0, validity_old=L._validity(old))
    assert not chk.ok and ("regular nodes" in chk.why or "did not measure better" in chk.why)


def _seen(not_concentric=(), bare=(), fanned=()):
    hole = SimpleNamespace(label="H1", centre=(5.0, 5.0, 0.0), look=["not_concentric"] if not_concentric else [])
    return SimpleNamespace(holes=[hole], summary={"holes_not_concentric": list(not_concentric),
                                                  "holes_without_rings": list(bare),
                                                  "holes_fanned_box": list(fanned)})


def test_a_hole_with_no_ring_before_is_not_a_washer_the_edit_spoilt():
    after = _seen(not_concentric=["H1"])
    assert "not concentric" in L.look_refusal(_seen(), after)             # (a sound washer spoilt: refused)
    assert L.look_refusal(_seen(bare=["H1"]), after) == ""                # (it had no ring at all: not refused)
    assert L.look_refusal(_seen(bare=["H1"]), _seen(fanned=["H1"])) == ""
    assert "square box" in L.look_refusal(_seen(), _seen(fanned=["H1"]))


def _two_holes(t1, t2, bare=(), total=None):
    """what the finder saw: two holes, each washer with so many 2:1 cells beside it (None: the hole has no washer)"""
    holes = [SimpleNamespace(label="H1", centre=(5.0, 5.0, 0.0), look=[]),
             SimpleNamespace(label="H2", centre=(25.0, 5.0, 0.0), look=[])]
    washers = {lab: SimpleNamespace(transition=list(range(t))) for lab, t in (("H1", t1), ("H2", t2)) if t is not None}
    return SimpleNamespace(holes=holes, washers=washers,
                           summary={"holes_without_rings": list(bare),
                                    "washer_transition_cells": sum(t or 0 for t in (t1, t2)) if total is None else total})


def test_a_washer_the_edit_made_brings_its_own_two_to_one_cells_and_is_not_charged_to_it():
    # AILOOP-16: H2 had no ring; the edit gave it a washer with three 2:1 cells beside it. The total rises (2 -> 5),
    # the washer that was there before is as it was: kept.
    assert L.look_refusal(_two_holes(2, None, bare=["H2"]), _two_holes(2, 3)) == ""
    # (the same rise at the washer that was there before: refused, and it names the hole)
    why = L.look_refusal(_two_holes(2, None, bare=["H2"]), _two_holes(5, 0))
    assert "2:1 transition cells" in why and "H1" in why and "2 -> 5" in why
    # (fewer at the old washer, a new washer elsewhere: kept)
    assert L.look_refusal(_two_holes(4, None, bare=["H2"]), _two_holes(1, 6)) == ""
    # (a finding without its washers - an older record - is still judged by the total)
    old = SimpleNamespace(holes=[], summary={"washer_transition_cells": 2})
    new = SimpleNamespace(holes=[], summary={"washer_transition_cells": 5})
    assert "2 -> 5" in L.look_refusal(old, new)


def _closed(conn, loops) -> bool:
    """every loop a run of real edges, its last node joined to its first, no node twice in one loop"""
    ee = RT._edge_elems(conn)
    return all(len(lp) >= 3 and len(set(lp)) == len(lp)
               and all((min(a, b), max(a, b)) in ee for a, b in zip(lp, lp[1:] + lp[:1], strict=True)) for lp in loops)


def _grid_without(nx, ny, gone):
    """an nx by ny grid of quads (node (i, j) = j * (nx + 1) + i) with the cells in `gone` left out"""
    quads = [[j * (nx + 1) + i, j * (nx + 1) + i + 1, (j + 1) * (nx + 1) + i + 1, (j + 1) * (nx + 1) + i]
             for j in range(ny) for i in range(nx) if (i, j) not in gone]
    return quads


def test_a_plain_region_gets_the_loops_it_always_got():
    conn = _grid_without(5, 5, {(2, 2)})
    loops = RT._loops(conn, frozenset(range(len(conn))))
    assert sorted(len(lp) for lp in loops) == [4, 20] and _closed(conn, loops)
    outer = max(loops, key=len)
    assert outer[0] == 0 and outer[1] == 1                    # (from its lowest node, the way the elements run)


def test_two_holes_that_share_a_node_come_out_as_closed_loops():
    # AILOOP-16: the holes at cells (1, 1) and (2, 2) touch at one node. Before, that node was walked once only and
    # the second hole's loop came out open - a caller then looked up a 'closing edge' that is no edge (KeyError).
    conn = _grid_without(5, 5, {(1, 1), (2, 2)})
    loops = RT._loops(conn, frozenset(range(len(conn))))
    assert sorted(len(lp) for lp in loops) == [4, 4, 20] and _closed(conn, loops)
    shared = 2 * 6 + 2
    assert sum(1 for lp in loops if shared in lp) == 2


def test_a_hole_whose_rim_meets_the_outer_edge_at_a_node_is_its_own_closed_loop():
    conn = _grid_without(4, 4, {(0, 0), (1, 1)})              # (the corner cell gone: the outline passes node 6 twice)
    loops = RT._loops(conn, frozenset(range(len(conn))))
    assert _closed(conn, loops) and sorted(len(lp) for lp in loops) == [4, 16]


def test_a_few_elements_turned_the_other_way_do_not_open_the_loops():
    # AILOOP-16: a mesh earlier edits left with some elements flipped. Before: open runs of two nodes.
    conn = _grid_without(6, 6, {(2, 2), (4, 3)})
    want = sorted(sorted(lp) for lp in RT._loops(conn, frozenset(range(len(conn)))))
    flipped = [q[::-1] if k in (0, 3, 7, 12, 13, 20, 33) else q for k, q in enumerate(conn)]
    loops = RT._loops(flipped, frozenset(range(len(flipped))))
    assert _closed(flipped, loops) and sorted(sorted(lp) for lp in loops) == want
    # (each loop runs the way most of its elements do: the outer one still counter-clockwise from node 0)
    outer = max(loops, key=len)
    assert outer[0] == 0 and outer[1] == 1


def test_a_whole_face_relay_is_judged_as_a_whole_and_the_worse_washers_are_named(monkeypatch):
    # AILOOP-16: the relay took every triangle off its face; one washer that was there came out worse. With the
    # washer veto (every other tool; no second look) that alone undoes it. Judged as a whole it goes on to the
    # second look, with the washer named in the numbers.
    old, new = _bent(((3, 10), (0, 6))), _bent(((0, 0), (0, 0)))
    f_old, f_new = F.find(old), F.find(new)
    C_new = F.element_geometry(new, F.conn_of(new))[0]
    touched = [e for e in range(new.n_elements) if C_new[e][0] > 3.0 and C_new[e][2] < 1e-9]
    res = SimpleNamespace(ok=True, frozen_ok=True, touched=touched, note="", mesh=new)
    kw = {"old": old, "new": new, "cad": None, "res": res, "f_old": f_old, "f_new": f_new,
          "area_old": list(range(len(old.quads), old.n_elements)), "settings": L.LoopSettings(), "median_size": 1.0,
          "validity_old": L._validity(old)}
    monkeypatch.setattr(L, "washer_refusal", lambda a, b: "it leaves a washer that is not concentric (H9)")
    monkeypatch.setattr(L, "spoilt_washers", lambda a, b: [SimpleNamespace(label="H9")])
    strict = L.check_edit(**kw)
    assert not strict.ok and "not concentric (H9)" in strict.why
    whole = L.check_edit(**kw, washer_veto=False)
    assert whole.ok, whole.why
    assert whole.numbers["washers_worse"] == {"first": "it leaves a washer that is not concentric (H9)",
                                              "holes": ["H9"]}
    # (the panel half of the founder's eye is no washer matter: it still refuses a whole-face relay)
    monkeypatch.setattr(L, "panel_refusal", lambda a, b: "it lowers the share of regular nodes on panel P1 (90% -> 80%)")
    assert "regular nodes" in L.check_edit(**kw, washer_veto=False).why


def test_the_whole_face_relay_says_it_is_judged_whole_and_the_area_tool_does_not():
    assert RT.REGION_TOOLS["face_rows_lattice"].get("judged_whole") is True
    assert not RT.REGION_TOOLS["area_rows_lattice"].get("judged_whole")


def test_a_hole_whose_rim_was_divided_anew_is_still_the_same_hole():
    # (a squashed hole built round again: its rim's centre moves a little; it is matched by place, within a quarter
    # of its own width)
    old = SimpleNamespace(holes=[SimpleNamespace(label="H1", centre=(5.0, 5.0, 0.0), state="full", rings=1)],
                          washers={}, summary={})
    of = L._old_hole_of(old)
    assert of(SimpleNamespace(centre=(5.3, 5.0, 0.0), across_mm=2.0)).label == "H1"
    assert of(SimpleNamespace(centre=(5.8, 5.0, 0.0), across_mm=2.0)) is None
    # (the washer that had a whole ring and has none now is named; a hole that had none before never is)
    new = SimpleNamespace(holes=[SimpleNamespace(label="H7", centre=(5.2, 5.0, 0.0), across_mm=2.0, state="broken",
                                                 rings=0, look=[])], washers={}, summary={})
    assert [h.label for h in L.spoilt_washers(old, new)] == ["H1"]
    old.holes[0].state = "broken"
    assert L.spoilt_washers(old, new) == []
