"""SHMESH-162: a round hole too close to an edge for a whole ring takes a ring cut by that edge - a box between two
edges (a groove's floor), a D beside one edge - drawn conformally (the faces beside the edges cut with it), each
piece counted by the angle it covers, the hole's count the same; too close, and it keeps no ring and says why."""
from __future__ import annotations

import math

import pytest

from meshpipeline.engines.gmsh import shell_features as SF


def _strip_floor(gmsh, x_hole: float, r: float = 5.0, two_walls: bool = True) -> list[int]:
    """A floor 16 wide (x -8 .. 8) and 80 long, walls up at x = 8 (and x = -8), a round hole at (x_hole, 0)."""
    occ = gmsh.model.occ
    floor = occ.addRectangle(-8, -40, 0, 16, 80)
    hole = occ.addDisk(x_hole, 0, 0, r, r)
    occ.cut([(2, floor)], [(2, hole)])
    occ.synchronize()
    walls = []
    for x in ((8.0, -8.0) if two_walls else (8.0,)):
        a = occ.addPoint(x, -40, 0)
        b = occ.addPoint(x, 40, 0)
        ln = occ.addLine(a, b)
        walls += occ.extrude([(1, ln)], 0, 0, 10)
    occ.synchronize()
    ff = gmsh.model.getEntities(2)
    occ.fragment(ff[:1], ff[1:])
    occ.synchronize()
    return [t for _d, t in gmsh.model.getEntities(2)]


def _run(gmsh, faces, h=5.0):
    tag_of = {t: i for i, t in enumerate(faces)}
    free0 = SF._free_length(gmsh)
    made, why = SF.imprint_cut_rings(gmsh, tag_of, dict.fromkeys(faces, h), low=None, high=None)
    return made, why, tag_of, free0


def test_a_hole_between_two_near_edges_takes_a_box_ring_cut_by_both(monkeypatch):
    gmsh = pytest.importorskip("gmsh")
    monkeypatch.setattr(SF, "CUT_RINGS", True)
    monkeypatch.setattr(SF, "STRIP_HOLES", False)
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        made, why, tag_of, free0 = _run(gmsh, _strip_floor(gmsh, 0.0))
        assert why == {} and len(made) == 1
        ring = made[0]
        assert ring["kind"] == "box" and ring["annulus"] in tag_of
        assert len(ring["ring"]) == 2 and len(ring["edge"]) == 2          # two lines across, two edge pieces
        # the cut stays conformal: no new free curve (the walls were cut with the floor)
        assert SF._free_length(gmsh) == pytest.approx(free0)
        # each edge piece is shared with a wall: the wall meets the ring node to node
        for c in ring["edge"]:
            assert len(gmsh.model.getAdjacencies(1, c)[0]) == 2
        counts = ring["counts"]
        assert all(v % 2 == 0 and v >= 2 for v in counts.values())
        out = sum(counts[c] for c in ring["ring"] + ring["edge"])
        assert sum(counts[c] for c in ring["hole"]) == out
        assert ring["turn"] == pytest.approx(2 * 3.141592653589793, rel=0.02)
    finally:
        gmsh.finalize()


def test_a_hole_beside_one_edge_takes_a_d_ring(monkeypatch):
    gmsh = pytest.importorskip("gmsh")
    monkeypatch.setattr(SF, "CUT_RINGS", True)
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        floor = occ.addRectangle(-40, -40, 0, 48, 80)
        hole = occ.addDisk(3.0, 0, 0, 3.0, 3.0)             # (2 from the wall at x = 8, under 1.5 widths of 3)
        occ.cut([(2, floor)], [(2, hole)])
        occ.synchronize()
        ln = occ.addLine(occ.addPoint(8, -40, 0), occ.addPoint(8, 40, 0))
        occ.extrude([(1, ln)], 0, 0, 10)
        occ.synchronize()
        ff = gmsh.model.getEntities(2)
        occ.fragment(ff[:1], ff[1:])
        occ.synchronize()
        made, why, _tag_of, free0 = _run(gmsh, [t for _d, t in gmsh.model.getEntities(2)])
        assert why == {} and len(made) == 1
        # (one arc of a circle round the hole, cut off by the wall: its corners on the wall open, not square)
        assert made[0]["kind"] == "one side" and len(made[0]["ring"]) == 1 and len(made[0]["edge"]) == 1
        arc = made[0]["ring"][0]
        lo, hi = gmsh.model.getParametrizationBounds(1, arc)
        for u, du in ((lo[0], 1e-3), (hi[0], -1e-3)):
            p0 = gmsh.model.getValue(1, arc, [u])
            p1 = gmsh.model.getValue(1, arc, [u + du * (hi[0] - lo[0])])
            assert abs(p0[0] - 8.0) < 1e-3                  # (its ends on the wall)
            # the angle inside the ring between the arc and the wall (the wall running on toward the hole's side)
            tx, ty = p1[0] - p0[0], p1[1] - p0[1]
            wy = -math.copysign(1.0, p0[1])
            ang = math.degrees(math.acos(ty * wy / math.hypot(tx, ty)))
            assert ang > 100.0
        assert SF._free_length(gmsh) == pytest.approx(free0)
    finally:
        gmsh.finalize()


def test_a_hole_with_room_all_round_is_left_to_the_washer_step():
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        floor = occ.addRectangle(-40, -40, 0, 80, 80)
        occ.cut([(2, floor)], [(2, occ.addDisk(0, 0, 0, 3.0, 3.0))])
        occ.synchronize()
        made, why, _t, _f = _run(gmsh, [t for _d, t in gmsh.model.getEntities(2)])
        assert made == [] and why == {}
    finally:
        gmsh.finalize()


def test_a_hole_the_edge_all_but_touches_keeps_no_ring_and_says_why():
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        made, why, _t, _f = _run(gmsh, _strip_floor(gmsh, 2.6, two_walls=False))
        assert made == [] and why == {"the hole all but cuts into an edge": 1}
    finally:
        gmsh.finalize()


def test_a_hole_in_a_narrow_strip_is_laid_out_as_a_box_and_mapped_pieces():
    """SHMESH-179: with the cut rings off, a hole in a strip between two near edges still takes its layout: a square
    box of two straight lines across the strip, the strip's two pieces beside it mapped as rows, every count held -
    rows across the strip on each line, the hole 2p + 2q round, even counts along where the walls beside the strip
    are met by the quad mesher."""
    gmsh = pytest.importorskip("gmsh")
    assert not SF.CUT_RINGS and SF.STRIP_HOLES
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        made, why, tag_of, free0 = _run(gmsh, _strip_floor(gmsh, 0.0))
        assert why == {} and len(made) == 1
        x = made[0]
        assert x["kind"] == "strip box" and x["annulus"] in tag_of
        assert len(x["ring"]) == 2 and len(x["edge"]) == 2
        counts = x["counts"]
        q, p = x["q"], x["p"]
        # (16 wide at 5: 3 across, 4 for kite corners; flat walls: even along)
        assert q == 4 and p == 4 and not x["odd"] and x["kite"]
        assert all(counts[c] == q for c in x["ring"]) and all(counts[c] == p for c in x["edge"])
        assert sum(counts[c] for c in x["hole"]) == 2 * (p + q) - 8
        for c in x["ring"]:                                  # (straight across, from wall to wall)
            lo, hi = gmsh.model.getParametrizationBounds(1, c)
            ys = [gmsh.model.getValue(1, c, [u])[1] for u in (lo[0], 0.5 * (lo[0] + hi[0]), hi[0])]
            assert max(ys) - min(ys) < 1e-6
        assert SF._free_length(gmsh) == pytest.approx(free0)
        assert len(x["pieces"]) == 2
        for tp, (sides, r, n) in x["pieces"].items():
            assert r == q and tp in tag_of
            a, e1, b, e2 = sides
            assert set(e1) <= set(x["ring"])
            assert n == 6                                      # (32 long at 5: about 6, even)
            assert not (set(a) | set(b)) & set(counts)         # (along: the fillets' plan, not held here)
            assert sum(counts[c] for c in e2) == q
    finally:
        gmsh.finalize()
