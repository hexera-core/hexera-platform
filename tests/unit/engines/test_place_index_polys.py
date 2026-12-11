# Responsibility: Verify CHAT-llm13 stage 3 on real gmsh meshes through the real FEA viewer hook: a swept-brick plate
# with a bore and a mid-surface shell (plates, and plates with a kept solid) are indexed by smooth region where the
# mesh is; each region's numbers are the result's own (the brick rows engines/solid_shape.measure writes, the heatmap
# engines/fea_view_quality.shell_fields colours by), a bore wall has its radius and elements round it, a plate its
# thickness, and a pick is matched to its region by where the picked face is (its centre and area on the pick).
# Boundaries: meshes made here with gmsh; the stored payload shape is the one dev stores (the hook's response as the
# viewer payload's `surface`, read from dev jobs 47c3d6c3 bricks / 9a2f977a shell + solid, 11 Dec); no customer file.
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

gmsh = pytest.importorskip("gmsh")

from meshpipeline.application import mesh_lookup as ML  # noqa: E402
from meshpipeline.engines import place_index_polys as PP  # noqa: E402

R_BORE = 8.0


def _brick_plate(ws: Path) -> list[int]:
    """A 60 x 40 x 10 mm plate with an 8 mm bore, swept bricks (4 layers), one part: Part_1 (as dev's hex plate)."""
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        occ = gmsh.model.occ
        r = occ.addRectangle(-0.03, -0.02, 0, 0.06, 0.04)
        d = occ.addDisk(0, 0, 0, R_BORE / 1e3, R_BORE / 1e3)
        out, _ = occ.cut([(2, r)], [(2, d)])
        occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 0.003)
        gmsh.option.setNumber("Mesh.RecombineAll", 1)
        gmsh.option.setNumber("Mesh.Algorithm", 8)
        occ.extrude(out, 0, 0, 0.01, numElements=[4], recombine=True)
        occ.synchronize()
        vols = [t for _d, t in gmsh.model.getEntities(3)]
        surfs = [t for _d, t in gmsh.model.getEntities(2)]
        gmsh.model.addPhysicalGroup(3, vols, name="Part_1")
        gmsh.model.addPhysicalGroup(2, surfs, name="Part_1")
        gmsh.model.mesh.generate(3)
        gmsh.write(str(ws / "mesh.msh"))
    finally:
        gmsh.finalize()
    (ws / "fea_plan.json").write_text(json.dumps({"base_size_m": 0.003, "zones": []}))
    (ws / "quality.json").write_text(json.dumps({"fea": {
        "shell": {"elements": {"from": "model", "kind": "solid", "words": ""}, "plate_elements": 0, "quads": 0,
                  "solid_elements": 1, "trias": 0, "walls_mm": []},
        "part_tags": {"Part_1": surfs}}}))
    return surfs


def _plates(ws: Path, *, solid: bool = False) -> None:
    """Two plates in an L (Mid_1 60 x 40 mm, 2 mm thick; Mid_2 60 x 30 mm, 3 mm), quads; with `solid`, a block kept
    solid beside them (tetrahedra, its skin the patch "Solid") - as dev's panels shell + Block solid."""
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        occ = gmsh.model.occ
        a = occ.addRectangle(0, 0, 0, 0.06, 0.04)
        b = occ.addRectangle(0, 0, 0, 0.06, 0.03)
        occ.rotate([(2, b)], 0, 0, 0, 1, 0, 0, np.pi / 2)
        occ.fragment([(2, a)], [(2, b)])
        blk = occ.addBox(0.08, 0, 0, 0.02, 0.02, 0.02) if solid else None
        occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 0.004)
        plates = [t for _d, t in gmsh.model.getEntities(2)
                  if blk is None or t not in [s for _dd, s in gmsh.model.getBoundary([(3, blk)], oriented=False)]]
        for t in plates:
            gmsh.model.mesh.setRecombine(2, t)
        gmsh.model.mesh.generate(3 if solid else 2)
        lo = sorted(plates, key=lambda t: gmsh.model.occ.getCenterOfMass(2, t)[2])
        gmsh.model.addPhysicalGroup(2, [lo[0]], name="Mid_1")
        gmsh.model.addPhysicalGroup(2, [lo[1]], name="Mid_2")
        tags = {"Mid_1": [lo[0]], "Mid_2": [lo[1]]}
        if blk is not None:
            skin = [s for _d, s in gmsh.model.getBoundary([(3, blk)], oriented=False)]
            gmsh.model.addPhysicalGroup(2, skin, name="Solid")
            gmsh.model.addPhysicalGroup(3, [blk], name="Solid")
            tags["Solid"] = skin
        gmsh.write(str(ws / "mesh.msh"))
    finally:
        gmsh.finalize()
    (ws / "fea_plan.json").write_text(json.dumps({"base_size_m": 0.004, "zones": []}))
    (ws / "quality.json").write_text(json.dumps({"fea": {
        "shell": {"elements": {"from": "default", "kind": "quads"}, "plate_elements": 1, "quads": 1,
                  "solid_elements": 1 if solid else 0, "trias": 0, "walls_mm": [2.0, 3.0]},
        "face_tags": tags}}))
    (ws / "shell.json").write_text(json.dumps({"mids": [
        {"id": "Mid_1", "body": "Part_1", "faces": ["Face_1", "Face_2"], "thickness_mm": 2.0},
        {"id": "Mid_2", "body": "Part_2", "faces": ["Face_7", "Face_8"], "thickness_mm": 3.0}]}))


def _hook(ws: Path) -> dict:
    from meshpipeline.engines.gmsh.spec import _viewer_surface
    resp = _viewer_surface()(ws, roles={}, units="m")
    assert resp and resp.get("patches"), "the FEA view was not built"
    return resp


def _pick(face: str, centre_mm, area_mm2) -> dict:
    """A face chip as the console sends it and the session keeps it (application/face_pick: id, label, sig in m)."""
    return {"id": face, "label": face.replace("_", " "),
            "sig": {"area_m2": area_mm2 * 1e-6, "centroid_m": [c / 1e3 for c in centre_mm], "normal": [0, 0, 1]}}


def test_a_brick_plate_is_indexed_by_region_with_the_results_own_brick_rows(tmp_path):
    from types import SimpleNamespace

    from meshpipeline.engines.gmsh.viewer_surface import read_msh
    from meshpipeline.engines.solid_shape import measure
    _brick_plate(tmp_path)
    resp = _hook(tmp_path)
    idx = resp["place_index"]
    assert idx["kind"] == "brick" and idx["rule"] == "CHAT-llm13"
    # one source: the whole mesh's brick rows are solid_shape.measure on every brick - the result's own function
    m = read_msh(tmp_path, by_face=True)
    hexes = np.concatenate([c for c in m["cells"] if c.shape[1] == 8])
    whole = measure(SimpleNamespace(nodes=np.asarray(m["points"]) * 1e3,
                                    blocks=[SimpleNamespace(kind="CHEXA", body="Part_1", conn=hexes + 1)]))
    assert idx["bricks"]["scaled_jacobian_brick"]["worst"] == round(whole["figures"]["scaled_jacobian_brick"]["worst"], 4)
    assert idx["bricks"]["aspect"]["worst"] == round(whole["figures"]["aspect"]["worst"], 4)
    # case (e): the bore wall is its own place - its radius, elements round it (the checks' count), its brick rows
    bore = [f for f in idx["faces"].values() if f.get("radius_mm")]
    assert len(bore) == 1 and abs(bore[0]["radius_mm"] - R_BORE) < 0.1
    assert abs(bore[0]["elements_around"] * 4 - bore[0]["elements"]) <= 4          # 4 layers of bricks round it
    for key, row in bore[0]["bricks"].items():
        low = row["op"] == ">="
        assert (row["worst"] >= idx["bricks"][key]["worst"]) if low else (row["worst"] <= idx["bricks"][key]["worst"])
    # its heatmap rows are the view's own (quality_fields on the drawn quads)
    assert set(bore[0]["quality"]) <= set(resp["quality_fields"]["metrics"])


def test_a_pick_on_the_bore_wall_finds_its_region_by_where_it_is(tmp_path):
    _brick_plate(tmp_path)
    idx = _hook(tmp_path)["place_index"]
    area = 2 * np.pi * R_BORE * 10.0
    at = ML.built_at(idx, [_pick("Face_12", [0.0, 0.0, 5.0], area)])
    got = at["faces"]["Face_12"]
    assert got["radius_mm"] and abs(got["radius_mm"] - R_BORE) < 0.1 and got["bricks"]
    assert got["matched"]["region"].startswith("Part_1")
    # the top face (its centre is the bore's axis too) is told apart by its area and height
    top = ML.built_at(idx, [_pick("Face_3", [0.0, 0.0, 10.0], 60 * 40 - np.pi * R_BORE ** 2)])["faces"]["Face_3"]
    assert not top.get("radius_mm") and top["normal"] in ([0.0, 0.0, 1.0], [0.0, 0.0, -1.0])
    # a pick far from the mesh is not held, with the nearest region it holds - never a guess
    far = ML.built_at(idx, [_pick("Face_99", [500.0, 500.0, 500.0], 10.0)])
    assert "faces" not in far and far["not_held"][0]["nearest_held"]


def test_a_shell_is_indexed_per_plate_with_its_thickness_and_the_heatmaps_numbers(tmp_path):
    _plates(tmp_path)
    resp = _hook(tmp_path)
    idx, qf = resp["place_index"], resp["quality_fields"]
    assert idx["kind"] == "shell" and set(idx["faces"]) == {"Mid_1", "Mid_2"}
    assert idx["faces"]["Mid_1"]["thickness_mm"] == 2.0 and idx["faces"]["Mid_2"]["thickness_mm"] == 3.0
    for key, m in qf["metrics"].items():
        worst = [f["quality"][key]["worst"] for f in idx["faces"].values() if key in f.get("quality", {})]
        if not worst:
            continue
        whole = m.get("min") if m.get("low") else m.get("max")
        if whole is not None:     # the regions' worst is the result's own figure for the whole mesh
            assert (min(worst) if m.get("low") else max(worst)) == pytest.approx(whole, abs=1e-3)
    # a pick of a CAD face of the plate: matched to its mid-face, with its thickness
    got = ML.built_at(idx, [_pick("Face_1", idx["faces"]["Mid_1"]["centre_mm"], 2400.0)])["faces"]["Face_1"]
    assert got["thickness_mm"] == 2.0 and got["matched"]["region"] == "Mid_1"


def test_a_shell_with_a_kept_solid_indexes_both(tmp_path):
    _plates(tmp_path, solid=True)
    idx = _hook(tmp_path)["place_index"]
    assert {"Mid_1", "Mid_2"} <= set(idx["faces"]) and any(n.startswith("Solid") for n in idx["faces"])
    body = ML.built_at(idx, [{"id": "Solid", "label": "the block"}])
    assert body["bodies"]["Solid"]["faces"] >= 1 or body.get("faces")


def test_the_stored_payload_carries_it_and_a_broken_mesh_never_fails(tmp_path):
    _brick_plate(tmp_path)
    resp = _hook(tmp_path)
    viewer = {"engine": "gmsh", "mesh_available": True, "surface": resp}        # as viewer_payload stores it
    assert ML.index_of(viewer)["kind"] == "brick"
    assert PP.build({"points": [[0, 0, 0]], "patches": [("Part_1", [[0, 5, 9, 2]])]}, units="m") is None
    assert PP.build(None, units="m") is None


def test_the_chat_overview_and_kind_lookups_read_bricks_and_bores(tmp_path):
    _brick_plate(tmp_path)
    idx = _hook(tmp_path)["place_index"]
    seen = ML.overview(idx)
    assert seen["bricks_whole_mesh"] == idx["bricks"]
    assert seen["worst_regions_by_brick_measure"]["scaled_jacobian_brick"][0]["worst"] == \
        idx["bricks"]["scaled_jacobian_brick"]["worst"]
    holes = ML.look(idx, {"kind": "hole"})["by_kind"]
    assert len(holes["faces"]) == 1 and next(iter(holes["faces"].values()))["radius_mm"]
