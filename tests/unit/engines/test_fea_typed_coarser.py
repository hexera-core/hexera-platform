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


def test_the_size_for_the_whole_mesh_is_said_as_measured_too():
    """Dev, 11 Dec, job 19ec1c38 (boss_two_sides, "hex mesh, 5 mm", handed to tetrahedra): the remark said "its
    elements are meshed at 5 mm, and nothing in them finer than 1.83 mm" beside the row "elements are about 2.93 mm,
    finer than the 5 mm asked"."""
    plan = {"user_sizes": {"Part_1": {"whole": True, "min_m": 5 * MM, "max_m": 5 * MM, "asked": "5 mm elements",
                                      "name": "the whole mesh"}},
            "zones": [{"id": "U1", "kind": "part", "user": "Part_1", "size_m": 5 * MM},
                      {"id": "W1", "kind": "wall", "user": "Part_1", "size_m": 1.83 * MM}]}
    assert "meshed at 5 mm" in P.user_words(plan)[0]                             # before meshing: the plan
    built = P.user_words(plan, {P.MEASURED_WHOLE: (2.93, False)})[0]
    assert built == ("You asked for 5 mm elements on the whole mesh: its elements came out at about 2.93 mm, finer "
                     "than the 5 mm asked.")
    assert P.user_words(plan, {P.MEASURED_WHOLE: (4.8, True)})[0].endswith("came out at about 4.8 mm.")


# ---------------------------------------------------------------------------------------------------------------------
# FAULT 9 on the real path (dev, 11 Dec, job 9239ff89, panels.step: faces picked on two bodies of an assembly, "3 mm
# here", came out at 1.02 mm): two separate sheets staged as an upload, the size read for the picked face, the plan
# made, and the mesh made on another machine from the payload alone (test_hex_to_solid._drive_on_a_mesh_machine).
# ---------------------------------------------------------------------------------------------------------------------

def _two_sheets():
    """Two separate 120 x 120 x 6 mm sheets, 20 mm apart: an assembly of two bodies."""
    from tests import fea_fixtures as fx

    return fx._compound(fx._box(0, 0, 0, 120, 120, 6), fx._box(0, 0, 26, 120, 120, 6))


def _face(ws, point_m, normal):
    from meshpipeline.cad import face_map as FM
    from meshpipeline.cad.scout import read_cad

    fm = FM.from_cad(read_cad(ws / "upload.step"), mm_per_unit=1.0, scale_to_m=0.001)
    k = FM.face_at(fm, point_m, normal)
    assert k is not None
    return {"id": fm.names[k], "label": FM.label(fm, k), "sig": FM.signature(fm, k)}


def _plane_size_mm(ws, side):
    """The median edge (mm) of the built tets' faces on the top (side=1) or bottom (side=-1) plane of the mesh."""
    import gmsh

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(str(ws / "mesh.msh"))
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        types, _e, conn = gmsh.model.mesh.getElements(3)
        npe = {t: gmsh.model.mesh.getElementProperties(t)[3] for t in types}
    finally:
        gmsh.finalize()
    xyz = np.asarray(xyz).reshape(-1, 3)
    idx = np.zeros(int(np.max(tags)) + 1, dtype=np.int64)
    idx[np.asarray(tags, dtype=np.int64)] = np.arange(len(tags))
    tet = np.concatenate([idx[np.asarray(c, dtype=np.int64).reshape(-1, npe[t])[:, :4]]   # corners, any order
                          for t, c in zip(types, conn)])
    z = xyz[:, 2]
    span = float(z.max() - z.min())
    on = np.abs(z - (z.max() if side > 0 else z.min())) < 1e-6 * span
    lengths = []
    for f in ((0, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3)):
        tri = tet[:, f][on[tet[:, f]].all(axis=1)]
        p = xyz[tri]
        lengths += [np.linalg.norm(p[:, i] - p[:, j], axis=1) for i, j in ((0, 1), (1, 2), (2, 0))]
    return float(np.median(np.concatenate(lengths))) * (1e3 if span < 1.0 else 1.0)    # metres staged, mm said


def _sheet_router(local: bool):
    import json

    from tests.unit.engines.test_fea_requirements import _ToolRouter

    from meshpipeline.contracts.model_inference import ModelRoundResult, ToolCallRequest
    from meshpipeline.engines import mesh_requirements as MR

    answer = {"stated_unit": "none", "element_kind": [], "other": [], "limits": [],
              "sizes": [{"what": "global", "value": 6, "unit": "mm", "quote": "6 mm"}],
              "local": [{"where": "here", "what": "size", "value": 15, "unit": "mm", "quote": "15 mm here"}]
              if local else []}
    return _ToolRouter(ModelRoundResult(tool_calls=(ToolCallRequest(
        id="call_abcdef123", name=MR.TOOL, arguments=json.dumps(answer)),)))


def test_a_face_picked_on_an_assembly_and_asked_coarser_comes_out_at_the_ask_on_the_real_path(tmp_path, monkeypatch):
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    import json

    from tests.unit.engines.test_fea_driver import _stage
    from tests.unit.engines.test_hex_to_solid import _drive_on_a_mesh_machine

    from meshpipeline.contracts.user_notes import read_remarks
    from meshpipeline.engines import fea_driver as FD

    def run(ws, local):
        state = {"purpose": "structural", "user_id": "u1",
                 "user_notes": [{"text": "6 mm", "source": "console"}]}
        if local:
            state["user_notes"].append({"text": "15 mm here", "source": "console", "faces": [top]})
        ok, marker, _said, trips = _drive_on_a_mesh_machine(ws, monkeypatch, state, _sheet_router(local))
        assert ok, marker
        assert trips == ["solid"]                                  # meshed far away, from the payload alone
        return ws

    ws = _stage(_two_sheets(), tmp_path / "sheets")
    top = _face(ws, [0.060, 0.060, 0.032], [0.0, 0.0, 1.0])       # the upper sheet's top face
    other = _face(ws, [0.060, 0.060, 0.000], [0.0, 0.0, -1.0])    # the lower sheet's bottom face, not picked
    run(ws, local=True)
    assert "fea_plan.json" in FD.PAYLOAD                         # the plan, its coarser place with it, rides along
    plan = json.loads((ws / "fea_plan.json").read_text())
    area = [z for z in plan["zones"] if z.get("user") == "Pick_1" and z.get("kind") == "area"]
    assert area and area[-1]["faces"] == [top["id"]] and area[-1]["size_m"] == pytest.approx(0.015)
    rows = json.loads((ws / "quality.json").read_text())["requirements"]["rows"]
    row = next(r for r in rows if r["field"] == "local")
    assert row["applied"] is True and row["met"] is True, row
    assert 0.5 * 15 <= row["measured"] <= 1.5 * 15, row
    alone = run(_stage(_two_sheets(), tmp_path / "global_only"), local=False)
    got = {top["id"]: _plane_size_mm(ws, 1), other["id"]: _plane_size_mm(ws, -1)}
    base = {top["id"]: _plane_size_mm(alone, 1), other["id"]: _plane_size_mm(alone, -1)}
    print("MEASURED picked run", got, "global only", base)
    assert 0.5 * 15 <= got[top["id"]] <= 1.5 * 15, got             # the ask on its face, not the 6 mm or finer
    assert got[top["id"]] > 1.5 * base[top["id"]], (got, base)      # coarser only because it was picked
    assert got[other["id"]] == pytest.approx(base[other["id"]], rel=0.15), (got, base)
    remarks = " ".join(str(r) for r in read_remarks(ws))
    # the result says the size measured on the picked face (14.96 mm here), never only the plan's
    assert f"are about {row['measured']:.4g} mm" in remarks and "not the 15 mm asked" not in remarks, remarks
    # ...and the size asked for the whole mesh as its own row measured it, never "meshed at 6 mm" beside it
    whole = next(r for r in rows if r["field"] == "global")
    assert f"came out at about {whole['measured']:.3g} mm" in remarks and "meshed at 6 mm" not in remarks, remarks
