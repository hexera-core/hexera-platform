# Responsibility: Verify INT-tmp24 - the geometry check's proposal of an assembly's openings gives every
# space it proposes a way in and a way out, and two openings of two spaces that face each other across
# a short gap are read as one joint between parts, never as an inlet and an outlet: a body and a cap
# whose recesses face each other 1.5 mm apart round a stem propose no inlet/outlet pair (and say so,
# with the blind hole that ends in the cap's material); a closed vessel with a wide feed and a small
# nozzle hole proposes both; two spaces facing away from each other (a valve drawn shut) are unchanged.
# Boundaries: OpenCASCADE primitives built in the test (metres); the fold on the split's answer dicts.
import math

import pytest

try:
    from OCP.BRep import BRep_Builder
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.TopoDS import TopoDS_Compound
except Exception:  # noqa: BLE001
    pytest.skip("OCP not available", allow_module_level=True)

from meshpipeline.cad import fluid_volume as fv
from meshpipeline.cad.fluid_volume_check import WAY_THROUGH_RULE, facing_joints, fold

MM = 1e-3


def _cyl(c, r, h, axis=(0, 0, 1)):
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*(v * MM for v in c)), gp_Dir(*axis)), r * MM, h * MM).Shape()


def _box(lo, hi):
    return BRepPrimAPI_MakeBox(gp_Pnt(*(v * MM for v in lo)), gp_Pnt(*(v * MM for v in hi))).Shape()


def _comp(*shapes):
    c = TopoDS_Compound()
    b = BRep_Builder()
    b.MakeCompound(c)
    for s in shapes:
        b.Add(c, s)
    return c


def _body_and_cap(dimple: bool = True):
    """A body with a cup recessed in its top (20 mm wide, 5 mm deep) and a stem standing in it, and a
    cap 1.5 mm above the body with a socket open at its bottom (16 mm wide) that the stem reaches up
    into, touching its roof - and, on the cap's flat side, a spray hole 1 mm across that ends 1 mm in."""
    body = BRepAlgoAPI_Cut(_cyl((0, 0, 0), 20, 50), _cyl((0, 0, 45), 10, 6)).Shape()
    body = BRepAlgoAPI_Fuse(body, _cyl((0, 0, 44), 2, 16)).Shape()            # the stem: up to z 60
    cap = BRepAlgoAPI_Cut(_box((-15, -15, 51.5), (15, 15, 70)), _cyl((0, 0, 51), 8, 9)).Shape()   # roof at 60
    if dimple:
        cap = BRepAlgoAPI_Cut(cap, _cyl((0, -16, 65), 0.5, 2, axis=(0, 1, 0))).Shape()       # to y = -14
    return _comp(body, cap)


def _vessel():
    """A closed vessel of two touching parts: a can fed through a 20 mm bore in its floor, and a lid with
    a nozzle hole 1 mm across through its flat top."""
    can = BRepAlgoAPI_Cut(_cyl((0, 0, 0), 30, 60), _cyl((0, 0, 5), 25, 56)).Shape()
    can = BRepAlgoAPI_Cut(can, _cyl((0, 0, -1), 10, 7)).Shape()
    lid = BRepAlgoAPI_Cut(_cyl((0, 0, 60), 30, 5), _cyl((0, 0, 59), 0.5, 7)).Shape()
    return _comp(can, lid)


def _facts(flow="internal"):
    return {"flow": flow, "input_kind": "body-surface", "body_kind": "single_solid", "solids": 2,
            "openings": [{"id": 1, "role": "inlet", "kind": "disc", "centroid_mm": [0.0, 0.0, 0.0]}], "notes": []}


def test_two_recesses_facing_across_a_short_gap_are_a_joint_not_an_inlet_and_an_outlet():
    x = fv.extract(_body_and_cap())
    assert x.found, x.reason
    ans = x.as_dict()
    # each space (the cup, the socket) has one opening, the two facing each other 1.5 mm apart
    assert [len(p["openings"]) for p in ans["passages"]] == [1, 1]
    joints = facing_joints(ans["passages"])
    assert len(joints) == 1 and joints[0][2] == pytest.approx(1.5, abs=0.05)
    # the spray hole is a blind hole: a closed space of its own, 1 mm deep, never part of the flow
    assert len(ans["blind_holes"]) == 1
    hole = ans["blind_holes"][0]
    assert hole["diameter_mm"] == pytest.approx(1.0, rel=0.02) and hole["depth_mm"] == pytest.approx(1.0, rel=0.05)
    facts = _facts()
    fold(facts, ans)
    # no inlet/outlet pair is invented: the reading the check had stands, and why is said
    assert facts["openings"] == _facts()["openings"]
    assert "openings_from" not in facts
    said = " ".join(facts["notes"])
    assert "face each other 1.5 mm apart" in said and "not an inlet and an outlet" in said
    assert "the hole 1 mm across at (" in said and "-15, 65) mm ends 1 mm in" in said
    assert "Add the inlet and the outlet on the picture" in said and WAY_THROUGH_RULE in said


def test_a_closed_vessel_with_a_small_nozzle_hole_proposes_its_feed_and_the_nozzle():
    x = fv.extract(_vessel())
    assert x.found, x.reason
    ans = x.as_dict()
    assert len(ans["passages"]) == 1
    ports = sorted(ans["passages"][0]["openings"], key=lambda o: o["area_mm2"])
    assert ports[0]["area_mm2"] == pytest.approx(math.pi * 0.25, rel=0.05)      # the nozzle hole
    assert not ports[0]["proposed"]                    # the widest-first rule alone left it out
    facts = _facts()
    fold(facts, ans)
    assert facts["openings_from"] == "fluid_volume"
    ops = facts["openings"]
    assert len(ops) == 2
    assert sorted(round(o["centroid_mm"][2]) for o in ops) == [0, 65]
    assert {o["role"] for o in ops} == {"inlet", "outlet"}
    assert not any("sealed into the wall" in n for n in facts["notes"])


# ------------------------------------------------------------------------ on the answer alone ----
def _op(c, n, area, proposed=True, clear=False):
    return {"centroid_mm": list(c), "normal": list(n), "area_mm2": area, "hole_mm2": area,
            "wh_mm": [2 * math.sqrt(area / math.pi)] * 2, "on_extremity": False, "clear_ahead": clear,
            "gap": False, "proposed": proposed}


def _answer(*passages):
    return {"found": True, "reason": "", "parts": 2, "caps": 6, "regions": 9, "seconds": 0.3,
            "pockets_left_out": 0, "passages": [{"volume_l": 0.002, "seed_mm": [0.0, 5.0, 60.0], "openings": list(p)}
                                                for p in passages]}


def test_the_side_of_a_joint_is_a_spaces_way_in_when_it_has_another_way_out():
    # the cap's socket reaches its spray hole: the socket's side of the joint is where the fluid comes in
    socket = [_op((0, 0, 51.5), (0, 0, -1), 200.0), _op((0, -15, 65), (0, -1, 0), 0.785, proposed=False, clear=True)]
    cup = [_op((0, 0, 50.0), (0, 0, 1), 250.0)]
    facts = _facts()
    fold(facts, _answer(socket, cup))
    ops = facts["openings"]
    assert len(ops) == 2
    assert sorted(round(o["centroid_mm"][2], 1) for o in ops) == [51.5, 65.0]
    assert any("face each other 1.5 mm apart" in n for n in facts["notes"])
    assert not any("opens into another part" in n for n in facts["notes"])     # the joint is said once


def test_two_spaces_facing_away_from_each_other_are_still_a_valve_drawn_shut():
    facts = _facts()
    fold(facts, _answer([_op((-30, 0, 0), (-1, 0, 0), 300.0)], [_op((30, 0, 0), (1, 0, 0), 300.0)]))
    assert len(facts["openings"]) == 2
    assert not any(WAY_THROUGH_RULE in n for n in facts["notes"])


def test_facing_openings_far_apart_or_off_axis_are_not_a_joint():
    far = _answer([_op((0, 0, 0), (0, 0, 1), 300.0)], [_op((0, 0, 40), (0, 0, -1), 300.0)])      # 40 mm, ~20 mm wide
    off = _answer([_op((0, 0, 0), (0, 0, 1), 300.0)], [_op((30, 0, 1.5), (0, 0, -1), 300.0)])
    assert facing_joints(far["passages"]) == [] and facing_joints(off["passages"]) == []
    facts = _facts()
    fold(facts, far)
    assert len(facts["openings"]) == 2
