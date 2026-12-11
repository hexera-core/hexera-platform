# Responsibility: Verify NOTE-51: a plain solid (a block, a cylinder, a sphere, a tube) is built at its plan's base size - a rules'
# wall zone coarser than the base never raises the size there - the round keeps its curve rule, and the CAD check reads a
# second-order mesh's curved surface and calls a solid's volume a volume.
# Boundaries: STEP files of shapes generated here, meshed by the FEA gmsh adapter (engines/gmsh/fea_adapter.mesh) from plan
# rows built here; no customer file, no driver run, no AI.
from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from meshpipeline.engines.fea_size_field import group_zones

gmsh = pytest.importorskip("gmsh")

#: the count promise's own band (a built count within 15% of the planned one)
BAND = 0.15
#: what dev's plans promised for these shapes (11 Dec): box_mm.3dm (40 x 30 x 20 mm) at 5.39 mm built 88 of them,
#: cylinder_in.3dm (2 in across, 3 in long) at 10.5 mm built 292
DEV_PLANNED = {"block": 1053, "cylinder": 931}
#: PLAN-fea-7: elements per quarter-turn of a round
PER_QUARTER = 4
#: fea_plan.PER_H3: the volume's share of the estimate (elements per base-size cube); the estimate is never under it
PER_H3 = 3.5


def test_a_rules_wall_zone_is_no_ask_and_a_users_area_is():
    walls = [{"id": "W1", "kind": "wall", "faces": ["Face_1"], "size_m": 0.015, "reach_m": 0.03}]
    assert "user" not in group_zones(walls)[0]
    picked = [{"id": "UA1", "kind": "area", "faces": ["Face_2"], "size_m": 0.03, "reach_m": 0.0, "user": "Pick_1"}]
    assert group_zones(picked)[0]["user"] is True
    typed = [{"id": "W2", "kind": "wall", "faces": ["Face_3"], "size_m": 0.03, "reach_m": 0.0, "user": "Pick_2"}]
    assert group_zones(typed)[0]["user"] is True


SHAPES = {
    # (radius of its round, its volume)
    "block": (None, 0.04 * 0.03 * 0.02),
    "cylinder": (0.0254, math.pi * 0.0254 ** 2 * 0.0762),
    "sphere": (0.05, 4.0 / 3.0 * math.pi * 0.05 ** 3),
    "tube": (0.03, math.pi * (0.03 ** 2 - 0.025 ** 2) * 0.1),
}


def _case(shape: str, ws: Path) -> float:
    """The shape as a STEP file and its plan as the rules make it: the base a tenth of the diagonal, every face a wall
    zone (2 elements through the part under it, PLAN-fea-3), every curved face its round (PLAN-fea-7), and the tube's
    5 mm wall its own wall zone. Returns the base."""
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add(shape)
        occ = gmsh.model.occ
        if shape == "block":
            occ.addBox(0, 0, 0, 0.04, 0.03, 0.02)
        elif shape == "cylinder":
            occ.addCylinder(0, 0, 0, 0, 0, 0.0762, 0.0254)
        elif shape == "sphere":
            occ.addSphere(0, 0, 0, 0.05)
        else:
            occ.cut([(3, occ.addCylinder(0, 0, 0, 0, 0, 0.1, 0.03))], [(3, occ.addCylinder(0, 0, 0, 0, 0, 0.1, 0.025))])
        occ.synchronize()
        gmsh.write(str(ws / "geometry.step"))
        box = gmsh.model.getBoundingBox(-1, -1)
        ext = [box[3] - box[0], box[4] - box[1], box[5] - box[2]]
        zones = []
        r = SHAPES[shape][0]
        for _d, t in gmsh.model.getEntities(2):
            b = gmsh.model.getBoundingBox(2, t)
            flat = min(range(3), key=lambda k: b[3 + k] - b[k])
            th = ext[flat] if b[3 + flat] - b[flat] < 1e-6 else max(ext)
            zones.append({"id": f"W{t}", "kind": "wall", "faces": [f"Face_{t}"], "size_m": th / 2.0, "reach_m": th})
            if gmsh.model.getType(2, t) != "Plane" and r:
                zones.append({"id": f"R{t}", "kind": "round", "faces": [f"Face_{t}"],
                              "size_m": 2 * math.pi * r / (4 * PER_QUARTER), "reach_m": 0.0})
                if shape == "tube":
                    zones.append({"id": f"T{t}", "kind": "wall", "faces": [f"Face_{t}"], "size_m": 0.0025,
                                  "reach_m": 0.005})
        base = 0.1 * math.dist(box[:3], box[3:])
    finally:
        gmsh.finalize()
    plan = {"base_size_m": base, "growth": 1.3, "zones": zones, "mesh": {"algorithm3d": "hxt"},
            "element": {"order": 2, "family": "tetrahedra", "solid_only": True}}
    (ws / "fea_plan.json").write_text(json.dumps(plan))
    return base


def _count(ws: Path) -> int:
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(str(ws / "mesh.msh"))
        return sum(len(t) for t in gmsh.model.mesh.getElements(3)[1])
    finally:
        gmsh.finalize()


@pytest.mark.parametrize("shape", list(SHAPES))
def test_a_plain_solid_is_built_at_its_plan(tmp_path, monkeypatch, shape):
    from meshpipeline.engines.gmsh import fea_adapter as FA

    monkeypatch.setenv("MESH_GMSH_THREADS", "1")
    base = _case(shape, tmp_path)
    assert FA.mesh(tmp_path) == 0
    n = _count(tmp_path)
    if shape in DEV_PLANNED:
        # the same base dev planned with, and the count within the promise's band
        assert abs(n - DEV_PLANNED[shape]) / DEV_PLANNED[shape] <= BAND, n
    # never coarser than the volume alone holds at the base (the surface, the rounds and a thin wall only add to it)
    floor = PER_H3 * SHAPES[shape][1] / base ** 3
    assert n >= floor, (n, floor)


def _volumes(ws: Path) -> tuple[float, float]:
    from meshpipeline.engines import cad_fidelity as CF
    from meshpipeline.engines.gmsh.viewer_surface import read_msh

    out = []
    for curved in (False, True):
        m = read_msh(ws, curved=curved)
        s = CF.join([CF._from_polys(m["points"], polys) for _n, polys in m["patches"]])
        out.append(float(CF.outward_volume(s) or CF.enclosed_volume(s)))
    return out[0], out[1]


def test_the_cylinder_keeps_its_volume_on_its_curved_surface(tmp_path, monkeypatch):
    """cylinder_in.3dm on dev: 292 elements and a volume read 10.3% under the CAD's. Built at its plan, its curved
    second-order surface holds the CAD's volume to well under 2%, and its straight chords alone hold less."""
    from meshpipeline.engines.gmsh import fea_adapter as FA

    monkeypatch.setenv("MESH_GMSH_THREADS", "1")
    _case("cylinder", tmp_path)
    assert FA.mesh(tmp_path) == 0
    cad = SHAPES["cylinder"][1]
    chords, curved = _volumes(tmp_path)
    assert abs(curved - cad) / cad < 0.01, (curved, cad)
    assert chords < curved


def test_a_solid_volume_is_said_as_a_volume(tmp_path):
    from meshpipeline.engines import cad_fidelity as CF

    (tmp_path / "fea_plan.json").write_text("{}")
    assert CF.is_solid_part(tmp_path, {})
    assert CF.is_solid_part(tmp_path / "x", {"quality": {"fea": {"plan": {"base_size_m": 0.005}}}})
    assert not CF.is_solid_part(tmp_path / "x", {})
    said = CF.concerns({"verdicts": {"volume": CF.CONCERN}, "volume": {"what": "solid", "error": -0.103}})
    assert said == ["The mesh's volume is 10.3% smaller than your CAD's."]
    fluid = CF.concerns({"verdicts": {"volume": CF.CONCERN}, "volume": {"what": "fluid", "error": 0.05}})
    assert fluid == ["The mesh's fluid volume is 5.0% larger than your CAD's."]
    body = CF.concerns({"verdicts": {"volume": CF.CONCERN}, "volume": {"what": "body", "error": 0.05}})
    assert body == ["The mesh's body volume is 5.0% larger than your CAD's."]
