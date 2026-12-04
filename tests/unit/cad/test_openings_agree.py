# Responsibility: Verify INS-41..44 - what the part check proposes and what the mesh setup measures agree: a way
# through a closed solid wider than every flat end is the flow (INS-41); declared ports that are the inside map's
# mouths are staged the surface way, never refused as flat ends of material (INS-42); a port off the plane of the
# flat faces near it is staged the surface way, never refused for its location (INS-43); and a staging stop is what
# the run's closing message says (INS-44).
# Boundaries: small synthetic facts, openings and workspaces; no CAD file, no mesher, no model.
from __future__ import annotations

import math

import pytest

from meshpipeline.application.geometry_check import wall_round_the_way
from meshpipeline.cad.cad_tessellate import FlatFacesMissPort, declared_are_mouths, held_to_declaration


# ------------------------------------------------------------------------------------------- INS-41 ----
def _disc(oid: int, x_mm: float, d_mm: float, role: str) -> dict:
    a = math.pi * d_mm * d_mm / 4.0
    return {"id": oid, "name": role, "role": role, "kind": "disc", "centroid_mm": [x_mm, 0.0, 1.5],
            "centroid_m": [x_mm / 1000.0, 0.0, 0.0015], "normal": [0.0, 0.0, -1.0], "area_mm2": a,
            "diameter_mm": d_mm}


def _mouth(z_mm: float, d_mm: float, mouths: int = 2) -> dict:
    return {"kind": "bore", "passage": True, "passage_mouths": mouths, "centroid_mm": [0.0, 0.0, z_mm],
            "area_mm2": math.pi * d_mm * d_mm / 4.0, "diameter_mm": d_mm}


def _fluid_facts(end_mm: float) -> dict:
    return {"input_kind": "fluid-domain", "body_kind": "single_solid", "flow": "internal",
            "inside": {"has_inside": True, "deepest_mm": [0.0, 0.0, 13.0]},
            "openings": [_disc(1, -30.0, end_mm, "inlet"), _disc(2, 30.0, end_mm, "outlet")],
            "seed_point_mm": [-24.0, 0.0, 1.5], "notes": []}


def test_a_hole_through_wider_than_every_flat_end_makes_the_part_its_wall():
    facts = _fluid_facts(5.0)                      # two 5 mm feet; a 25 mm hole right through
    wall_round_the_way(facts, [_mouth(26.0, 25.0), _mouth(0.0, 25.0)])
    assert (facts["input_kind"], facts["body_kind"], facts["flow"]) == ("body-surface", "hollow_wall", "internal")
    assert all(o["role"] == "not_an_opening" for o in facts["openings"])
    assert facts["seed_point_mm"] == [0.0, 0.0, 13.0]                # on the way, never in the metal
    [said] = facts["notes"]
    assert "INS-41" in said and "the fluid volume itself" in said and "25 mm across" in said


def test_a_fluids_own_bolt_holes_narrower_than_its_ends_keep_it_the_fluid():
    facts = _fluid_facts(50.0)                     # INS-18: 10 mm bolt holes through a fluid with 50 mm ends
    wall_round_the_way(facts, [_mouth(26.0, 10.0), _mouth(0.0, 10.0)])
    assert facts["input_kind"] == "fluid-domain"
    assert [o["role"] for o in facts["openings"]] == ["inlet", "outlet"] and not facts["notes"]


@pytest.mark.parametrize("change", [
    {"input_kind": "body-surface"},                # already read as a wall
    {"inside": {"has_inside": False}},             # no way through
])
def test_nothing_changes_off_the_rule(change):
    facts = {**_fluid_facts(5.0), **change}
    wall_round_the_way(facts, [_mouth(26.0, 25.0), _mouth(0.0, 25.0)])
    assert facts["input_kind"] == change.get("input_kind", "fluid-domain")
    assert [o["role"] for o in facts["openings"]] == ["inlet", "outlet"]


def test_a_dead_end_or_ring_ends_are_not_this_rule():
    facts = _fluid_facts(5.0)
    wall_round_the_way(facts, [_mouth(26.0, 25.0, mouths=1)])         # a pocket, not a way through
    assert facts["input_kind"] == "fluid-domain"
    facts = _fluid_facts(5.0)
    facts["openings"][0]["kind"] = "ring"                               # an annulus' end: not a flat end
    wall_round_the_way(facts, [_mouth(26.0, 25.0), _mouth(0.0, 25.0)])
    assert facts["input_kind"] == "fluid-domain"


# ------------------------------------------------------------------------------------------- INS-42 ----
_MOUTHS = [{"centroid_mm": [0.0, 0.0, 3.9], "normal": [0, 0, -1], "diameter_mm": 20.5},
           {"centroid_mm": [-8.6, 22.0, 72.9], "normal": [0.63, -0.57, 0.53], "diameter_mm": 4.4},
           {"centroid_mm": [8.6, 22.0, 72.9], "normal": [-0.63, -0.57, 0.53], "diameter_mm": 4.4}]


def _port(name: str, at_mm, wh_mm) -> dict:
    return {"name": name, "near_m": tuple(v / 1000.0 for v in at_mm), "area_m2": wh_mm[0] * wh_mm[1] * 1e-6,
            "d_m": None, "wh_m": (wh_mm[0] / 1000.0, wh_mm[1] / 1000.0)}


def test_ports_on_the_maps_mouths_are_the_mouths():
    ports = [_port("1", (0.0, 0.0, 3.9), (20.9, 15.8)), _port("2", (-8.62, 22.04, 72.88), (12.12, 1.5)),
             _port("3", (8.62, 22.04, 72.88), (12.12, 1.5))]
    assert declared_are_mouths(ports, _MOUTHS)


def test_a_port_the_user_put_elsewhere_is_not_a_mouth():
    ports = [_port("1", (0.0, 0.0, 3.9), (20.9, 15.8)), _port("2", (-8.62, 22.04, 72.88), (12.12, 1.5)),
             _port("3", (8.0, 0.0, 0.3), (4.0, 4.0))]                   # a flat end of metal by the inlet
    assert not declared_are_mouths(ports, _MOUTHS)


def test_two_ports_never_share_one_mouth_and_unlocated_ports_say_nothing():
    twice = [_port("a", (-8.62, 22.04, 72.88), (12.12, 1.5)), _port("b", (-8.6, 22.0, 72.9), (12.12, 1.5))]
    assert not declared_are_mouths(twice, _MOUTHS[1:2])
    unlocated = [_port("1", (0.0, 0.0, 3.9), (20.9, 15.8)), {"name": "2", "near_m": None, "area_m2": 1e-5}]
    assert not declared_are_mouths(unlocated, _MOUTHS)


# ------------------------------------------------------------------------------------------- INS-43 ----
def _ring(c_mm, bore_mm2: float, metal_mm2: float) -> dict:
    c = [v / 1000.0 for v in c_mm]
    return {"area": metal_mm2 * 1e-6, "centroid": c, "opening": {"area": bore_mm2 * 1e-6, "centroid": c}}


BOX = ((-0.015875, -0.022225, -0.022225), (0.003175, 0.022225, 0.022225))


def _collar_ports(inlet_x_mm: float) -> list[dict]:
    a = math.pi * 31.8 ** 2 / 4.0 * 1e-6
    return [{"name": "inlet", "near_m": (inlet_x_mm / 1000.0, 0.0, 0.0), "area_m2": a, "d_m": 0.0318},
            {"name": "outlet", "near_m": (0.0, 0.0, 0.0), "area_m2": a, "d_m": 0.0318}]


def test_a_port_off_the_plane_of_the_faces_near_it_is_staged_the_surface_way():
    # a short collar: the inlet's threaded end has no flat face; the nearest flat face is a step 10 mm down the
    # bore, about as near the inlet as the outlet's end face (abc 140630)
    staged = {"inlet": _ring((0.0, 0.0, 0.0), 790.0, 660.0), "outlet": _ring((-5.56, 0.0, 0.0), 792.0, 86.0)}
    planes = {"inlet": ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0)), "outlet": ((-0.00556, 0.0, 0.0), (1.0, 0.0, 0.0))}
    with pytest.raises(FlatFacesMissPort, match="INS-43"):
        held_to_declaration(staged, _collar_ports(-15.87), *BOX, planes=planes)


def test_without_the_planes_or_in_the_faces_plane_it_stays_the_binders_to_say():
    staged = {"inlet": _ring((0.0, 0.0, 0.0), 790.0, 660.0), "outlet": _ring((-5.56, 0.0, 0.0), 792.0, 86.0)}
    held_to_declaration(staged, _collar_ports(-15.87), *BOX)                       # as before: no raise
    # two coplanar faces equally near a port in their plane: the binder settles it, as before
    flat = {"a": _ring((0.0, 0.01, 0.0), 300.0, 100.0), "b": _ring((0.0, -0.01, 0.0), 300.0, 100.0)}
    flat_planes = {k: (tuple(v["centroid"]), (1.0, 0.0, 0.0)) for k, v in flat.items()}
    ports = [{"name": "p", "near_m": (0.0, 0.0, 0.0), "area_m2": 300e-6, "d_m": None},
             {"name": "q", "near_m": (0.0, -0.01, 0.0), "area_m2": 300e-6, "d_m": None}]
    held_to_declaration(flat, ports, *BOX, planes=flat_planes)


# ------------------------------------------------------------------------------------------- INS-44 ----
def test_a_staging_stop_is_what_the_closing_message_says(tmp_path):
    from meshpipeline.cad.internal_surface import STAGING_GATE, record_staging_stop
    from meshpipeline.contracts.failure_cause import describe
    from meshpipeline.engines.preflight import read_refusal

    why = ("the fluid cannot be closed off from this surface: the surface passes through itself - 184 of its faces "
           "lie inside the part's own material, about (-0.2, 0.0, 74.3) mm - so the shells that overlap there need "
           "joining into one closed solid (a CAD repair) before the fluid can be closed off. The openings on the "
           "picture are not the problem.")
    record_staging_stop(tmp_path, "snappyHexMesh", why)
    ref = read_refusal(tmp_path)
    assert ref is not None and ref.gate == STAGING_GATE and ref.facts["rule"] == "INS-44"
    what, nxt = describe(ref.cause, ref.facts)
    assert "a CAD repair" in what and "No mesh was built: the snapped cube mesh could not prepare" in what
    assert "the notes above" not in what
    assert "would stop the same way" in nxt


def test_an_empty_stop_records_nothing(tmp_path):
    from meshpipeline.cad.internal_surface import record_staging_stop
    from meshpipeline.engines.preflight import read_refusal

    record_staging_stop(tmp_path, "cfMesh", "   ")
    assert read_refusal(tmp_path) is None
