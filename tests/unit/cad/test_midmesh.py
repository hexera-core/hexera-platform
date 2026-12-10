# Responsibility: Verify MIDMESH-1..6 (cad/midmesh): the master side of every wall is chosen so the walls stay joined
# (a parity union-find over pairs and shared edges), a node moves to the crossing of its faces' mid-planes (least-norm),
# junction nodes that meet are made one, and on real B-rep shapes (a T, an L, a plate with a hole) the plan picks one
# connected skin, bridges the T and keeps the hole.
# Boundaries: small shapes drawn here (tests/shell_fixtures); no mesher run, no store.
from __future__ import annotations

import math

import numpy as np
import pytest

from meshpipeline.cad import midmesh as mm


def test_parity_keeps_links_that_agree_and_refuses_one_that_contradicts():
    uf = mm.Parity(3)
    assert uf.link(0, 1, 1)
    assert uf.link(1, 2, 1)
    assert uf.find(0)[1] == uf.find(2)[1]            # 0 and 2 on one side
    assert not uf.link(0, 2, 1)                       # opposite would contradict
    assert uf.link(0, 2, 0)


def test_sides_follow_the_longer_shared_edges_then_the_area():
    # two walls (0|1) and (2|3); 0-2 share a long edge, 1-3 a long one too, 0-3 a short one: 0-3 is refused
    master, counts = mm.choose_sides(4, [(0, 1), (2, 3)], [(0, 2, 5.0), (1, 3, 5.0), (0, 3, 1.0)], [2, 1, 2, 1])
    assert master == {0, 2}
    assert counts["links_refused"] == 1 and counts["groups"] == 1


def test_a_tee_opens_toward_the_rib_side():
    # plate: bottom 0 pairs with tops 1 and 2; rib: 3 | 4. Rib 3 shares an edge with top 1, rib 4 with top 2: the
    # side with the tops and one rib face holds the shared edge, so it is the master even though the bottom is larger
    master, _c = mm.choose_sides(5, [(0, 1), (0, 2), (3, 4)], [(1, 3, 100.0), (2, 4, 100.0)],
                                 [200.0, 95.0, 95.0, 60.0, 60.0])
    assert {1, 2} <= master and 0 not in master
    assert len(master & {3, 4}) == 1


def test_least_norm_move_is_the_bisector_at_a_square_corner():
    n = np.array([[0.0, 0.0, 1.0], [1.0, 0.0, 0.0]])
    d, how = mm.least_norm_move(n, np.array([2.0, 3.0]))
    assert how == "corner"
    assert np.allclose(d, [3.0, 0.0, 2.0])


def test_least_norm_move_on_one_face_or_tangent_faces_is_along_the_normal():
    n = np.array([[0.0, 0.0, 1.0], [math.sin(0.05), 0.0, math.cos(0.05)]])
    d, how = mm.least_norm_move(n, np.array([2.0, 2.0]))
    assert how == "normal"
    assert abs(np.linalg.norm(d) - 2.0) < 1e-9


def test_merge_close_joins_junction_nodes_and_drops_the_collapsed_band():
    # two quads either side of a zero-width band quad (nodes 2,3 and 4,5 coincide pairwise after a junction move)
    xyz = np.array([[0, 0, 0], [0, 1, 0], [1, 0, 0], [1, 1, 0], [1, 0, 0], [1, 1, 0], [2, 0, 0], [2, 1, 0]], float)
    els = [np.array([0, 2, 3, 1]), np.array([2, 4, 5, 3]), np.array([4, 6, 7, 5])]
    among = np.array([False, False, True, True, True, True, False, False])
    new_xyz, new_els, old_to_new, kept = mm.merge_close(xyz, els, among, 0.1)
    assert len(new_xyz) == 6 and kept == [0, 2]
    assert old_to_new[2] == old_to_new[4] and old_to_new[3] == old_to_new[5]
    assert mm.pieces(len(new_xyz), new_els) == 1
    assert len(mm.free_edges(new_els)) == 6


def test_pieces_and_free_edges():
    els = [np.array([0, 1, 2]), np.array([3, 4, 5])]
    assert mm.pieces(6, els) == 2
    assert len(mm.free_edges(els)) == 6


def test_the_judgement_calls_take_facts_and_return_one_choice():
    assert mm.choose_master_side(mm.SideFacts(join=(10.0, 30.0), area=(5.0, 1.0))) == 1
    assert mm.choose_master_side(mm.SideFacts(join=(10.0, 10.2), area=(5.0, 1.0))) == 0
    assert mm.wall_end_kind(mm.EndFacts(wall_shares=(0.5, 0.5), meets_both_sides=False)) == "junction"
    assert mm.wall_end_kind(mm.EndFacts(wall_shares=(0.5, 0.5), meets_both_sides=True)) == "rim"
    assert mm.wall_end_kind(mm.EndFacts(wall_shares=(0.9, 0.1), meets_both_sides=False)) == "rim"
    assert mm.face_is_junction_fillet(mm.TurnFacts(partner_turn_deg=90.0, even_partner=False))
    assert not mm.face_is_junction_fillet(mm.TurnFacts(partner_turn_deg=90.0, even_partner=True))
    assert mm.bridge_choice([3.0, 1.2, 0.9]) == 2 and mm.bridge_choice([2.0]) is None
    assert mm.same_direction(5.0) and not mm.same_direction(30.0)
    assert mm.corner_move_ok(1.5) and not mm.corner_move_ok(10.0)
    assert mm.too_thick(mm.ThickFacts(thickness_mm=12.0, median_mm=3.0, width_mm=8.0))
    assert not mm.too_thick(mm.ThickFacts(thickness_mm=4.0, median_mm=4.0, width_mm=3.0, alone=False))
    assert mm.swap_to_partner(mm.SwapFacts(master_meshes=False, partner_meshes=True, partner_alone=True))
    assert not mm.swap_to_partner(mm.SwapFacts(master_meshes=False, partner_meshes=False, partner_alone=True))


def test_a_master_face_that_does_not_mesh_gives_its_place_to_its_partner():
    master = {0, 2}
    partners = {0: {1}, 1: {0}, 2: {3}, 3: {2}}
    notes, counts = [], {}
    mm._swap_unmeshable([None] * 4, master, partners, lambda fs, ids: {i for i in ids if i != 0}, notes, counts)
    assert master == {1, 2} and counts["swapped_to_partner"] == 1
    assert not mm.too_thick(mm.ThickFacts(thickness_mm=3.0, median_mm=3.0, width_mm=40.0))


pytest.importorskip("OCP.BRepPrimAPI")


def _plan(shape):
    return mm.plan(shape, mm_per_unit=1.0)


def test_tee_plan_is_one_skin_with_a_bridge_under_the_rib():
    from tests import shell_fixtures as sx

    p = _plan(sx.t_joint(5.0, 4.0))
    assert len(p.pairs) >= 3 and abs(p.t_med - 5.0) < 1.01
    assert p.bridges == 1
    # the plate's top faces (either side of the rib) and one rib face are the master
    assert len(p.master) == 3


def test_angle_plan_takes_one_side_and_no_bands():
    from tests import shell_fixtures as sx

    p = _plan(sx.l_angle(4.0, 4.0))
    assert len(p.master) == 2 and not p.bands


def test_a_rounded_box_keeps_its_walls_paired():
    # a hollow box with rounded vertical corners: the flat sides also read the inner corners' cylinders, but each has an
    # even other side, so none is taken for a junction fillet
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    def rounded(x0, y0, z0, x1, y1, z1, r):
        b = BRepPrimAPI_MakeBox(gp_Pnt(x0, y0, z0), gp_Pnt(x1, y1, z1)).Shape()
        f = BRepFilletAPI_MakeFillet(b)
        ex = TopExp_Explorer(b, TopAbs_EDGE)
        while ex.More():
            e = TopoDS.Edge_s(ex.Current())
            pts = mm._edge_samples(e, 2)
            if abs(pts[0, 0] - pts[1, 0]) < 1e-9 and abs(pts[0, 1] - pts[1, 1]) < 1e-9:
                f.Add(r, e)
            ex.Next()
        return f.Shape()

    outer = rounded(0, 0, 0, 80, 60, 40, 10.0)
    inner = rounded(3, 3, -1, 77, 57, 41, 7.0)
    p = _plan(BRepAlgoAPI_Cut(outer, inner).Shape())
    assert len(p.pairs) >= 8 and abs(p.t_med - 3.0) < 0.1
    assert len(p.master) >= 8


def test_plate_with_hole_keeps_its_hole():
    from tests import shell_fixtures as sx

    p = _plan(sx.plate_with_hole(3.0, 10.0))
    assert len(p.master) == 1
    assert len(mm.hole_loops(p)) == 1


def test_a_face_that_hung_the_mesher_is_meshed_from_the_other_side_and_bridged():
    # MIDMESH-9: a plate of two halves (two faces a side); one master face hangs the mesher: its partner takes its
    # place, the step between the two sides is bridged, the hung face is never put back, and it is found by centre/area
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    from OCP.GProp import GProp_GProps

    a =BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(50, 40, 3)).Shape()
    b = BRepPrimAPI_MakeBox(gp_Pnt(50, 0, 0), gp_Pnt(100, 40, 3)).Shape()
    p = _plan(BRepAlgoAPI_Fuse(a, b).Shape())
    assert len(p.master) == 2 and p.bridges == 0
    k = min(p.master)
    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(p.faces[k], g)
    c = g.CentreOfMass()
    assert mm.face_at(p, (c.X(), c.Y(), c.Z() + 0.5), g.Mass() * 1.02) == k
    other = next(iter(p.partners[k]))
    assert mm.set_aside(p, {k}) == [k]
    assert k not in p.master and other in p.master and len(p.master) == 2
    assert p.bridges == 1 and p.counts["hung_swapped"] == 1
    # the step's bridge goes onto the partner's mid-surface: its nodes move half the wall, to z = 1.5
    assert list(p.bands.values()) == [{other}]
    b = next(iter(p.bands))
    moved = mm.move_nodes(np.array([[50.0, 20.0, 0.4], [50.0, 20.0, 2.6]]), p)
    assert moved.how == ["junction", "junction"] and np.allclose(moved.xyz[:, 2], 1.5, atol=1e-6), (b, moved)
    assert mm.set_aside(p, {other}) == []            # its partner hung too: the hung face is not put back
    assert other in p.master


def _gap(shape, xyz) -> float:
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt

    ds = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*xyz)).Vertex(), shape)
    return float(ds.Value())


@pytest.mark.parametrize("strips", [True, False])
def test_the_mid_faces_meet_at_the_tee_crossing(monkeypatch, strips):
    # MIDMESH-10: the T's mid-planes cross at x = 100, z = 2.5: the offset faces stop short of it (the plate's tops by
    # half the rib, the rib by half the plate); the strips carry them there
    from tests import shell_fixtures as sx

    monkeypatch.setattr(mm, "JUNCTION_STRIPS", strips)
    p = _plan(sx.t_joint(5.0, 4.0))
    comp, made = mm.mid_faces(p)
    if strips:
        assert made["strips"] >= 2
        assert _gap(comp, (100.0, 50.0, 2.5)) < 0.05
        assert _gap(comp, (101.0, 50.0, 2.5)) < 0.05 or _gap(comp, (99.0, 50.0, 2.5)) < 0.05
        assert _gap(comp, (100.0, 50.0, 4.0)) < 0.05          # the rib's sheet down to the plate's middle
    else:
        assert made["strips"] == 0 and _gap(comp, (100.0, 50.0, 2.5)) > 1.0


def test_the_mid_faces_of_an_angle_meet_at_its_corner():
    from tests import shell_fixtures as sx

    p = _plan(sx.l_angle(4.0, 4.0))
    comp, _made = mm.mid_faces(p)
    assert _gap(comp, (2.0, 40.0, 2.0)) < 0.05
    assert _gap(comp, (2.0, 40.0, 3.0)) < 0.05 and _gap(comp, (3.0, 40.0, 2.0)) < 0.05


def test_a_node_on_the_plate_moves_half_the_wall_in_and_reads_the_wall():
    from tests import shell_fixtures as sx

    p = _plan(sx.flat_plate(5.0))
    k = next(iter(p.master))
    z = 5.0 if mm.FaceProbe(p.faces[k], 0.5, 1.0).near(np.array([50.0, 50.0, 5.0]))[0] < 1e-6 else 0.0
    moved = mm.move_nodes(np.array([[50.0, 50.0, z]]), p)
    assert abs(moved.xyz[0, 2] - 2.5) < 1e-6
    assert abs(moved.wall[0] - 5.0) < 1e-6
    assert moved.r_err[0] < 1e-6


def _draft():
    face = {"four_sided": False, "sides_mm": None, "default": {"size_mm": 3.0, "mapped": False}}
    return {"faces": [{**face, "id": "F1"}, {**face, "id": "F2", "four_sided": True, "sides_mm": [60, 4, 60, 4]},
                      {**face, "id": "F3", "four_sided": True, "sides_mm": [100, 18, 80, 18]},
                      {**face, "id": "F4", "four_sided": True, "sides_mm": [40, 30, 40, 30]},
                      {**face, "id": "F5", "four_sided": True, "sides_mm": [100, 12, 100, 12]},
                      {**face, "id": "F6", "four_sided": True, "sides_mm": [5, 0.01, 5, 0.01]}],
            "strips": [{"id": "F2", "width_mm": 4.0, "default": {"rows": 2}},
                       {"id": "F6", "width_mm": 0.01, "default": {"rows": 1}}],
            "holes": [{"id": "H1", "face": "F1", "shape": "round", "diameter_mm": 6.0, "to_edge_mm": 40.0,
                       "to_line_mm": 20.0, "to_hole_mm": 30.0, "default": {"rings": 1, "ring_mm": 2.0, "count": 12}},
                      {"id": "H2", "face": "F1", "shape": "round", "diameter_mm": 6.0, "to_edge_mm": 40.0,
                       "to_line_mm": 2.5, "to_hole_mm": 30.0, "default": {"rings": 1, "ring_mm": 1.0, "count": 12}},
                      {"id": "H3", "face": "F5", "shape": "round", "diameter_mm": 30.0, "to_edge_mm": 9.0,
                       "default": {"rings": 0, "why": "larger than the washer limit (6 element sizes across)"}},
                      {"id": "H4", "face": "F1", "shape": "other", "diameter_mm": 9.0, "to_edge_mm": 40.0,
                       "default": {"rings": 0, "why": "shared with another face"}}]}


def test_default_plan_lays_rows_on_strips_and_bands_only():
    from meshpipeline.engines import midmesh_run as mr

    plan = mr.default_plan(_draft(), "rows")
    # a strip keeps its rows; a sliver is left to the mesher; a band (long sides 3x the short) gets rows about a size
    # wide; a squarish face and a face with a hole get none; no rings in "rows"
    assert plan["strips"] == {"F2": {"rows": 2}, "F3": {"rows": 6}}
    assert "holes" not in plan


def test_default_plan_rings_fit_the_room_and_are_as_wide_as_the_rim_spacing():
    from meshpipeline.engines import midmesh_run as mr

    notes: list = []
    holes = mr.default_plan(_draft(), "rings", notes)["holes"]
    pitch = math.pi * 6.0 / 12
    # SHMESH-191: ONE ring - the concentric washer - its layers by the fastener rule (a 6 mm hole: one)
    assert holes["H1"] == {"rings": 1, "ring_mm": round(pitch, 3), "count": 12, "washer_layers": 1}
    assert holes["H2"] == {"rings": 1, "ring_mm": round(pitch, 3), "count": 12, "washer_layers": 1}
    # past the washer limit: still ringed (SHMESH-184), elements about a size long round it
    assert holes["H3"] == {"rings": 1, "ring_mm": round(math.pi * 30.0 / 32, 3), "count": 32, "washer_layers": 1}
    assert "H4" not in holes                                       # no washer for its own reason: none, said
    assert [(n["hole"], n["rings"]) for n in notes] == [("H4", 0)]
    assert notes[0]["why"] == "shared with another face"
