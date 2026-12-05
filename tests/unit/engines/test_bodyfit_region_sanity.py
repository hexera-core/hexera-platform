"""INT-tmp41: a fluid region that is plainly not the part's inside is delivered, never as a clean mesh.

Synthetic shapes only: a hollow box whose meshed fluid is two tiny discs, a fluid equal to a solid body, an opening lid
far smaller than its mark, two openings in separate spaces, a short reducer ring (a real flow, never flagged for being
short), and a good passage."""
from __future__ import annotations

import json
import math

import numpy as np
import pytest

from meshpipeline.contracts import decision_record as dr
from meshpipeline.engines import verdict_limits as VL
from meshpipeline.engines.bodyfit import region_sanity as RS
from meshpipeline.engines.workspace_facts import REGION_FILE, region_problems


def box(lo, hi, *, inward: bool = False) -> np.ndarray:
    """The 12 triangles of an axis box, wound outward (or inward: a cavity's wall seen from the solid)."""
    x0, y0, z0 = lo
    x1, y1, z1 = hi
    p = np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                  [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]], float)
    q = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    t = []
    for a, b, c, d in q:
        t += [(a, b, c), (a, c, d)]
    T = p[np.asarray(t)]
    return T[:, ::-1] if inward else T


def vol(T) -> float:
    a, b, c = T[:, 0], T[:, 1], T[:, 2]
    return abs(float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum())) / 6.0


def disc_m3(d_m: float, t_m: float) -> float:
    return math.pi * d_m * d_m / 4.0 * t_m


ROLES = {"inlet": "inlet", "outlet": "outlet"}


def test_a_box_cavity_with_two_tiny_discs_meshed_is_flagged() -> None:
    # a closed hollow box, 100 mm outside, 6 mm walls: the inside map reads the space within its skin
    skin = np.concatenate([box((0, 0, 0), (0.1, 0.1, 0.1)), box((0.006, 0.006, 0.006), (0.094, 0.094, 0.094),
                                                                  inward=True)])
    from meshpipeline.cad.inside_space import read_inside_or_none
    from meshpipeline.cad.open_ends import surface
    imap = read_inside_or_none(surface(skin))
    assert imap is not None
    inside = imap.enclosed_volume + sum(p.volume for p in imap.passages())
    assert inside == pytest.approx(1e-3, rel=0.2)
    # the fluid meshed: a 20 mm disc 3 mm thick under each opening, each its own piece
    lid = math.pi * 0.02 ** 2 / 4.0
    facts = {"fluid_m3": 2 * disc_m3(0.02, 0.003), "part_inside_m3": inside, "input_kind": "body-surface",
             "lids_m2": {"inlet": lid, "outlet": lid}, "marks_m2": {"inlet": lid, "outlet": lid},
             "spaces": [["inlet"], ["outlet"]], "roles": ROLES,
             "wall_m2": 2 * (lid + math.pi * 0.02 * 0.003)}
    got = {p["code"]: p for p in RS.judge(facts)}
    assert {"few_percent", "not_joined"} <= set(got)
    assert got["few_percent"]["words"].startswith("The fluid meshed is only 0.2")
    assert "check the openings" in got["few_percent"]["words"]
    assert all(p["rule"] == RS.RULE_REGION_SANITY == "INT-tmp41" for p in got.values())


def test_a_fluid_equal_to_a_solid_body_is_flagged_on_a_body_surface_upload_only() -> None:
    block = box((0, 0, 0), (0.008, 0.006, 0.005))
    bodies = RS.closed_shell_volumes(block)
    assert bodies == [pytest.approx(0.008 * 0.006 * 0.005)]
    facts = {"fluid_m3": 1.01 * bodies[0], "body_m3": bodies, "input_kind": "body-surface", "roles": ROLES}
    assert [p["code"] for p in RS.judge(facts)] == ["is_a_body"]
    # a fluid domain IS its body, as declared
    assert RS.judge({**facts, "input_kind": "fluid-domain"}) == []
    # an open piece is no body
    assert RS.closed_shell_volumes(block[:-2]) == []


def test_an_opening_lid_far_smaller_than_its_mark_is_flagged() -> None:
    mark = RS.mark_area_m2({"name": "inlet", "diameter_mm": 40.0})
    assert mark is not None and mark == pytest.approx(math.pi * 0.04 ** 2 / 4.0)
    assert RS.mark_area_m2({"width_mm": 10.0, "height_mm": 4.0}) == pytest.approx(40e-6)
    assert RS.mark_area_m2({"area_mm2": 12.0}) == pytest.approx(12e-6)
    assert RS.mark_area_m2({"name": "wall"}) is None
    small = math.pi * 0.005 ** 2 / 4.0               # a 5 mm bolt hole beside the 40 mm port marked
    facts = {"lids_m2": {"inlet": small, "outlet": mark}, "marks_m2": {"inlet": mark, "outlet": mark}}
    got = RS.judge(facts)
    assert [p["code"] for p in got] == ["patch_small"]
    assert got[0]["openings"] == ["inlet"]
    assert "1.6% of the size you marked" in got[0]["words"]
    # a lid larger than its mark (a mark in another unit) is not this check's
    assert RS.judge({"lids_m2": {"inlet": 10 * mark}, "marks_m2": {"inlet": mark}}) == []


def test_two_openings_in_separate_spaces_are_flagged_but_fed_spaces_pass() -> None:
    got = RS.judge({"spaces": [["inlet"], ["outlet"]], "roles": ROLES})
    assert [p["code"] for p in got] == ["not_joined"]
    assert "2 separate pieces" in got[0]["words"] and "only inlet" in got[0]["words"]
    # INS-53's separate spaces, each with an inlet and an outlet of its own, are two flows: no problem
    roles = {**ROLES, "inlet_2": "inlet", "outlet_2": "outlet"}
    assert RS.judge({"spaces": [["inlet", "outlet"], ["inlet_2", "outlet_2"]], "roles": roles}) == []


def test_a_short_ring_passage_is_not_flagged_for_being_short() -> None:
    # a reducer ring 12 mm long, 35 mm in and 27 mm out: a real flow, though its openings outweigh its wall
    d1, d2, L = 0.035, 0.027, 0.012
    lids = {"inlet": math.pi * d1 * d1 / 4.0, "outlet": math.pi * d2 * d2 / 4.0}
    wall = math.pi * (d1 + d2) / 2.0 * L
    assert sum(lids.values()) > wall
    metal = math.pi * ((d1 + 0.004) ** 2 - d1 ** 2) / 4.0 * L
    fluid = math.pi * ((d1 + d2) / 2.0) ** 2 / 4.0 * L
    got = RS.judge({"lids_m2": lids, "marks_m2": dict(lids), "wall_m2": wall, "fluid_m3": fluid,
                    "part_inside_m3": fluid + metal, "body_m3": [metal], "input_kind": "body-surface",
                    "spaces": [], "roles": ROLES})
    assert got == []


def test_a_good_passage_passes() -> None:
    # a 20 mm square duct 200 mm long in 5 mm walls: fluid, its wall and its two lids
    d, L, w = 0.02, 0.2, 0.005
    lid = d * d
    metal = ((d + 2 * w) ** 2 - d * d) * L
    facts = {"fluid_m3": d * d * L, "wall_m2": 4 * d * L, "part_inside_m3": metal + d * d * L,
             "body_m3": [metal], "input_kind": "body-surface", "lids_m2": {"inlet": lid, "outlet": lid},
             "marks_m2": {"inlet": 0.95 * lid, "outlet": 1.05 * lid}, "spaces": [], "roles": ROLES}
    assert RS.judge(facts) == []
    assert RS.headline([]) == ""


def test_the_problem_reaches_the_verdict_first_and_never_as_a_pass(tmp_path) -> None:
    ws = tmp_path
    rec = {"openings": {}, "roles": ROLES, "stls": {}}
    fluid = {"ok": True, "spaces": [{"openings": ["inlet"], "volume_m3": 1e-6},
                                    {"openings": ["outlet"], "volume_m3": 1e-6}]}
    out = RS.check(ws, {"input_kind": "body-surface"}, rec, fluid)
    assert out["words"].startswith("The fluid meshed is 2 separate pieces")
    assert out["choices"] == [RS.REMARK_CHOICE]
    assert json.loads((ws / REGION_FILE).read_text())["problems"][0]["code"] == "not_joined"
    q = region_problems(ws)
    assert q["region_not_inside"] == ["not_joined"]
    inputs = VL.inputs_for(engine="bodyfit", topology="internal", manifest={"quality": q}, valid=True)
    first = inputs["limits"][0]
    assert first["key"] == "region_is_inside" and first["rule"] == "INT-tmp41"
    assert VL.words(first).startswith("The fluid meshed is 2 separate pieces")
    assert first["choices"][0]["label"] == "Mark the openings again"
    assert dr.verdict(inputs) == (dr.OUTCOME_CONCERNS, dr.VER_CONCERNS)
    # INT-tmp45: the way forward rides on the mesh's quality record, and the delivered run offers it (optional)
    assert q["region_way"] == RS.REGION_WAY
    from meshpipeline.pipeline.engine_fallback import improvement_offer
    offer = improvement_offer({"engine": "bodyfit", "mesh_manifest": {"quality": q}})
    assert offer is not None and offer["optional"] is True and offer["reply"] == "mark the openings again"
    assert offer["text"] == RS.REGION_WAY["words"]
    # a region with no problem writes no row
    RS.check(ws, {}, {"openings": {}, "roles": ROLES, "stls": {}}, {"ok": True})
    assert region_problems(ws) == {}
    assert VL.region_inside_row({}) is None
