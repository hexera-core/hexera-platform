# Responsibility: Verify NOTE-55: a size typed for picked faces that is coarser than the rules' sizes there (a 2 mm sheet's walls at 1 mm, "3 mm here") is held on those faces whatever the base, the other faces keep theirs, the element count goes down, a round keeps its size, and the result says the size measured.
# Boundaries: plan rows and gmsh meshes of plates made here; no CAD file, no driver run.
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines import fea_plan as P

MM = 1e-3


def _walls(faces):
    return [{"id": f"W{f}", "kind": "wall", "faces": [f], "size_m": 1 * MM, "reach_m": 2 * MM, "thickness_m": 2 * MM}
            for f in faces]


def test_a_size_typed_coarser_than_the_walls_is_held_as_a_coarser_place():
    sizes = {"Pick_1": {"faces": ["Face_1", "Face_5"], "min_m": 3 * MM, "max_m": 3 * MM}}
    out = P.user_sized(_walls(["Face_1", "Face_2", "Face_5"]), sizes)
    area = next(z for z in out if z.get("user") == "Pick_1" and z["kind"] == "area")
    assert area["coarser"] is True and area["rule_coarser"] == P.RULE_TYPED_COARSER
    assert next(z for z in out if z["id"] == "WFace_2")["size_m"] == pytest.approx(1 * MM)   # the face not picked


def test_a_size_typed_finer_than_the_rules_is_no_coarser_place():
    sizes = {"Pick_1": {"faces": ["Face_1"], "min_m": 0.5 * MM, "max_m": 0.5 * MM}}
    area = next(z for z in P.user_sized(_walls(["Face_1", "Face_2"]), sizes) if z.get("kind") == "area")
    assert "coarser" not in area


gmsh = pytest.importorskip("gmsh")


def _plates(ask: bool) -> dict:
    """Two bonded 2 mm plates (60 x 60 and 20 x 20), every flat face on a wall at 1 mm under a 10 mm base; the large
    plate's bottom and the small plate's top picked at 3 mm."""
    from meshpipeline.engines.gmsh import fea_adapter as FA
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("plates")
        a = gmsh.model.occ.addBox(0, 0, 0, 60 * MM, 60 * MM, 2 * MM)
        b = gmsh.model.occ.addBox(20 * MM, 20 * MM, 2 * MM, 20 * MM, 20 * MM, 2 * MM)
        gmsh.model.occ.fragment([(3, a)], [(3, b)])
        gmsh.model.occ.synchronize()
        box = {t: gmsh.model.getBoundingBox(2, t) for _d, t in gmsh.model.getEntities(2)}
        flat = [t for t, bb in box.items() if abs(bb[5] - bb[2]) < 1e-5]
        picked = [next(t for t in flat if box[t][2] < 1e-5), next(t for t in flat if abs(box[t][2] - 4 * MM) < 1e-5)]
        zones = _walls([f"Face_{t}" for t in flat])
        if ask:
            zones = P.user_sized(zones, {"Pick_1": {"faces": [f"Face_{t}" for t in picked],
                                                    "min_m": 3 * MM, "max_m": 3 * MM}})
        gmsh.option.setNumber("Mesh.MeshSizeMax", 10 * MM)
        for k in ("Mesh.MeshSizeExtendFromBoundary", "Mesh.MeshSizeFromPoints", "Mesh.MeshSizeFromCurvature"):
            gmsh.option.setNumber(k, 0)
        bg = FA.size_fields(gmsh, {"base_size_m": 10 * MM, "growth": P.GROWTH, "zones": zones}, set(box))
        gmsh.model.mesh.field.setAsBackgroundMesh(bg)
        gmsh.model.mesh.generate(3)
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        xyz = np.asarray(xyz).reshape(-1, 3)
        idx = np.zeros(int(tags.max()) + 1, dtype=np.int64)
        idx[tags] = np.arange(len(tags))

        def med(t):
            _e, n = gmsh.model.mesh.getElementsByType(2, t)
            p = xyz[idx[np.asarray(n).reshape(-1, 3)]]
            return float(np.median(np.concatenate([np.linalg.norm(p[:, i] - p[:, j], axis=1)
                                                   for i, j in ((0, 1), (1, 2), (2, 0))]))) / MM
        return {"picked": [med(t) for t in picked], "other": [med(t) for t in flat if t not in picked],
                "tets": len(gmsh.model.mesh.getElementsByType(4)[0])}
    finally:
        gmsh.finalize()


def test_picked_faces_asked_coarser_than_their_walls_come_out_at_the_ask():
    """FAULT 9 (dev, 11 Dec): three faces on a thin-sheet assembly asked "3 mm" under a 71 mm base came out at 1.02 mm -
    the walls of the faces behind them reached over them, and the size field took the smaller."""
    plain, asked = _plates(False), _plates(True)
    assert all(m == pytest.approx(3.0, rel=0.1) for m in asked["picked"])
    assert all(m == pytest.approx(1.0, rel=0.1) for m in asked["other"])       # the other faces keep their size
    assert asked["tets"] < plain["tets"]


def test_a_round_keeps_its_face_and_edges_beside_a_face_asked_coarser():
    from meshpipeline.engines.gmsh import fea_adapter as FA
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("round")
        box = gmsh.model.occ.addBox(0, 0, 0, 0.04, 0.04, 0.004)
        hole = gmsh.model.occ.addCylinder(0.02, 0.02, 0, 0, 0, 0.004, 0.003)
        gmsh.model.occ.cut([(3, box)], [(3, hole)])
        gmsh.model.occ.synchronize()
        faces = {t: gmsh.model.getBoundingBox(2, t) for _d, t in gmsh.model.getEntities(2)}
        top = next(t for t, bb in faces.items() if bb[2] > 0.004 - 1e-5)
        bore = next(t for t, bb in faces.items() if bb[3] - bb[0] < 0.007 and bb[5] - bb[2] > 0.003)
        zones = [{"id": "UP1", "kind": "area", "faces": [f"Face_{top}"], "size_m": 0.003, "user": "Pick_1",
                  "coarser": True},
                 {"id": "H1", "kind": "hole", "faces": [f"Face_{bore}", f"Face_{top}"], "size_m": 0.0005,
                  "radius_m": 0.003}]
        f = gmsh.model.mesh.field.add("Constant")
        out = FA._off_coarse(gmsh, [f], zones, 0.01, lambda n: [int(str(n).split("_")[1])])
        assert out == [f]                       # the picked face carries the round's zone: nothing taken off it
        zones[1]["faces"] = [f"Face_{bore}"]
        r = FA._off_coarse(gmsh, [f], zones, 0.01, lambda n: [int(str(n).split("_")[1])])[0]
        rim = {abs(t) for _d, t in gmsh.model.getBoundary([(2, bore)], oriented=False, combined=False)}
        kept = set(gmsh.model.mesh.field.getNumbers(r, "CurvesList"))
        assert rim <= kept                      # the hole's rim keeps the hole's size
        assert top not in set(gmsh.model.mesh.field.getNumbers(r, "SurfacesList"))
    finally:
        gmsh.finalize()


def test_the_result_says_the_size_measured_never_the_plan_beside_it():
    plan = {"user_sizes": {"Pick_1": {"faces": ["Part_2_Face_3"], "min_m": 3 * MM, "max_m": 3 * MM,
                                      "quote": "all of these at 3mm", "name": "the 3 faces you picked"}},
            "zones": [{"id": "UP1", "kind": "area", "faces": ["Part_2_Face_3"], "size_m": 3 * MM, "user": "Pick_1"}],
            "part_sizes": {"parts": [{"id": "Part_1"}, {"id": "Part_2"}]}}
    planned = P.user_words(plan)[0]
    assert "meshed at 3 mm" in planned
    short = P.user_words(plan, {"Pick_1": (1.02, False)})[0]
    assert "came out at about 1.02 mm, not the 3 mm asked" in short and "meshed at" not in short
    met = P.user_words(plan, {"Pick_1": (2.97, True)})[0]
    assert met.endswith("came out at about 2.97 mm.")
