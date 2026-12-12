# Responsibility: Pin CHAT-llm13's place index - the delivered FEA solid mesh face by face (size on and behind the
# face, quality worst and typical with its limit, the plan there, elements through the wall and round a hole, the
# neighbours) - built where the mesh is, carried home in the viewer payload or beside a kept mesh's stand-in, and equal
# to the FEA checks' own numbers.
# Boundaries: small gmsh meshes of several shape classes built here (plate with holes, flanged pipe, bracket, a thin
# sheet assembly); the real viewer hook and the real stand-in writer; no worker, no object store, no model.
from __future__ import annotations

import base64
import json
import math
import time
from pathlib import Path
from types import SimpleNamespace

import gmsh
import numpy as np
import pytest

from meshpipeline.engines import bucket_files as BF
from meshpipeline.engines import fea_checks
from meshpipeline.engines import place_index as PI


def _shape(kind: str) -> None:
    occ = gmsh.model.occ
    if kind == "plate_holes":
        plate = occ.addBox(0, 0, 0, 0.04, 0.02, 0.002)
        holes = [occ.addCylinder(x, 0.01, -0.001, 0, 0, 0.004, 0.00225) for x in (0.01, 0.03)]
        occ.cut([(3, plate)], [(3, h) for h in holes])
    elif kind == "flanged_pipe":
        tube = occ.addCylinder(0, 0, 0, 0, 0, 0.04, 0.01)
        flange = occ.addCylinder(0, 0, 0, 0, 0, 0.003, 0.02)
        body, _m = occ.fuse([(3, tube)], [(3, flange)])
        bore = occ.addCylinder(0, 0, -0.001, 0, 0, 0.042, 0.008)
        occ.cut(body, [(3, bore)])
    elif kind == "bracket":
        base = occ.addBox(0, 0, 0, 0.03, 0.02, 0.003)
        web = occ.addBox(0, 0, 0, 0.003, 0.02, 0.03)
        body, _m = occ.fuse([(3, base)], [(3, web)])
        hole = occ.addCylinder(0.018, 0.01, -0.001, 0, 0, 0.005, 0.003)
        occ.cut(body, [(3, hole)])
    elif kind == "sheet_assembly":
        occ.addBox(0, 0, 0, 0.04, 0.03, 0.001)
        occ.addBox(0, 0, 0.004, 0.04, 0.03, 0.0015)
    occ.synchronize()


def _mesh(ws: Path, kind: str, size: float) -> None:
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add(kind)
        _shape(kind)
        for _d, tag in gmsh.model.getEntities(2):
            gmsh.model.addPhysicalGroup(2, [tag])
        for _d, tag in gmsh.model.getEntities(3):
            gmsh.model.addPhysicalGroup(3, [tag])
        gmsh.option.setNumber("Mesh.MeshSizeMax", size)
        gmsh.option.setNumber("Mesh.MeshSizeMin", size / 3)
        gmsh.model.mesh.generate(3)
        gmsh.write(str(ws / "mesh.msh"))
    finally:
        gmsh.finalize()


def _checks_mesh(ws: Path) -> SimpleNamespace:
    """The mesh as the FEA checks read it (node ids, coordinates, each CAD face's triangles by node id)."""
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(str(ws / "mesh.msh"))
        ids, xyz, _p = gmsh.model.mesh.getNodes()
        faces = {}
        for _d, tag in gmsh.model.getEntities(2):
            types, _e, nodes = gmsh.model.mesh.getElements(2, tag)
            for t, n in zip(types, nodes, strict=True):
                if t == 2:
                    faces[int(tag)] = np.asarray(n, dtype=np.int64).reshape(-1, 3)
        return SimpleNamespace(node_ids=np.asarray(ids), xyz=np.asarray(xyz).reshape(-1, 3), faces=faces)
    finally:
        gmsh.finalize()


def _round_face(ws: Path, radius: float) -> str:
    """The cylindrical face of a hole of `radius` (its points all at that distance from an axis through z)."""
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(str(ws / "mesh.msh"))
        for _d, tag in gmsh.model.getEntities(2):
            b = gmsh.model.getBoundingBox(2, tag)
            if (abs((b[3] - b[0]) / 2 - radius) < radius * 0.05 and abs((b[4] - b[1]) / 2 - radius) < radius * 0.05
                    and b[5] - b[2] > radius / 2):
                return f"Face_{tag}"
    finally:
        gmsh.finalize()
    raise AssertionError("no hole face")


def _flat_face(ws: Path, z: float) -> str:
    """The flat face lying at height `z`."""
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(str(ws / "mesh.msh"))
        for _d, tag in gmsh.model.getEntities(2):
            b = gmsh.model.getBoundingBox(2, tag)
            if abs(b[2] - z) < 1e-7 and abs(b[5] - z) < 1e-7:
                return f"Face_{tag}"
    finally:
        gmsh.finalize()
    raise AssertionError("no flat face")


def _side_face(ws: Path, y: float) -> str:
    """The flat face lying at y = `y`."""
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(str(ws / "mesh.msh"))
        for _d, tag in gmsh.model.getEntities(2):
            b = gmsh.model.getBoundingBox(2, tag)
            if abs(b[1] - y) < 1e-7 and abs(b[4] - y) < 1e-7:
                return f"Face_{tag}"
    finally:
        gmsh.finalize()
    raise AssertionError("no side face")


def _ws(tmp_path: Path, kind: str, size: float = 0.003, plan: dict | None = None) -> Path:
    ws = tmp_path / kind
    ws.mkdir()
    _mesh(ws, kind, size)
    (ws / "fea_plan.json").write_text(json.dumps(plan or {"base_size_m": size, "zones": []}))
    (ws / "quality.json").write_text("{}")
    return ws


def _hook(ws: Path) -> dict:
    from meshpipeline.engines.gmsh.spec import _viewer_surface
    return _viewer_surface()(ws, roles={}, units="m")


def _f32(b64: str) -> np.ndarray:
    return np.frombuffer(base64.b64decode(b64), dtype="<f4")


@pytest.mark.parametrize("kind", ["plate_holes", "flanged_pipe", "bracket", "sheet_assembly"])
def test_every_face_is_indexed_with_the_checks_own_size_and_the_views_own_quality(tmp_path, kind):
    ws = _ws(tmp_path, kind)
    resp = _hook(ws)
    index = resp["place_index"]
    faces = index["faces"]
    drawn = {p["name"]: p["tri_count"] for p in resp["patches"]}
    assert set(faces) == set(drawn)                                     # every face the user can pick
    assert all(faces[n]["tris"] == drawn[n] for n in drawn)
    # the size on a face is the FEA checks' own (engines/fea_checks.face_sizes: the median surface edge), in mm
    sizes = fea_checks.face_sizes(_checks_mesh(ws), {n: int(n.split("_")[1]) for n in faces})
    for name, row in faces.items():
        assert row["edge_mm"][1] == pytest.approx(sizes[name] * 1e3, rel=1e-3)
        assert row["edge_mm"][0] <= row["edge_mm"][1] <= row["edge_mm"][2]
        assert row["behind"] > 0 and len(row["behind_mm"]) == 3
    # the quality at a face is the heatmap's own figures for that face, against the result's limit
    qf = resp["quality_fields"]
    for name, row in faces.items():
        for key, q in row["quality"].items():
            v = _f32(qf["patches"][name][f"{key}_b64"])
            low = bool(qf["metrics"][key].get("low"))
            assert q["worst"] == pytest.approx(float(v.min() if low else v.max()), abs=1e-4)
            assert q["typical"] == pytest.approx(float(np.median(v)), abs=1e-4)
            assert q["limit"] == pytest.approx(qf["metrics"][key]["limit"])
    # neighbours: each shares an edge, and is itself indexed
    assert all(set(r.get("next_to") or {}) <= set(faces) for r in faces.values())
    if kind != "sheet_assembly":
        assert all(r.get("next_to") for r in faces.values())


def test_a_hole_carries_the_checks_count_round_it_and_a_wall_its_count_through_it(tmp_path):
    ws = _ws(tmp_path, "plate_holes")
    hole = _round_face(ws, 0.00225)
    top = _flat_face(ws, 0.002)
    plan = {"base_size_m": 0.003, "zones": [
        {"id": "H1", "kind": "hole", "faces": [hole], "size_m": 0.001, "radius_m": 0.00225, "rule": "PLAN-fea-4",
         "why": "a 4.5 mm hole"},
        {"id": "W1", "kind": "wall", "faces": [top], "size_m": 0.001, "thickness_m": 0.002, "rule": "PLAN-fea-3",
         "why": "a 2 mm wall"},
        {"id": "T1_1", "kind": "wall_spot", "faces": [top], "size_m": 0.0005, "thickness_m": 0.0012,
         "at_m": [0.02, 0.01, 0.002], "radius_m": 0.004, "rule": "PLAN-fea-3", "why": "a 1.2 mm thin spot"}]}
    (ws / "fea_plan.json").write_text(json.dumps(plan))
    faces = _hook(ws)["place_index"]["faces"]
    rules = fea_checks.measure(_checks_mesh(ws), plan)
    spot = rules["hot_spots"]["short"][0]                               # short at this size: the checks' own row
    h = faces[hole]
    assert h["radius_mm"] == pytest.approx(2.25) and h["planned"][0]["rule"] == "PLAN-fea-4"
    want = math.pi / 2 * 2.25 / h["edge_mm"][1]
    assert h["per_quarter_turn"] == pytest.approx(want, abs=0.01)
    assert h["per_quarter_turn"] == pytest.approx(spot["per_quarter_turn"], abs=0.01)
    assert h["elements_around"] == pytest.approx(4 * want, abs=0.1)
    rows = {w["zone"]: w for w in rules["through_wall"]["short"]}
    t = faces[top]
    assert t["through_wall"] == pytest.approx(2.0 / t["edge_mm"][1], abs=0.01)
    assert t["through_wall"] == pytest.approx(rows["W1"]["elements"], abs=0.01)
    # the thin spot: its place and the checks' own count through it (engines/fea_checks.spot_size)
    (s1,) = t["thin_spots"]
    assert s1["at_mm"] == [20.0, 10.0, 2.0] and s1["through_wall"] == pytest.approx(rows["T1_1"]["elements"], abs=0.01)
    from meshpipeline.application import mesh_lookup
    seen = mesh_lookup.overview(_hook(ws)["place_index"])
    assert seen["thinnest_walls"][0]["through_wall"] == min(s1["through_wall"], t["through_wall"])


def test_a_mesh_kept_in_the_bucket_brings_its_index_home_beside_its_stand_in(tmp_path):
    # THE REAL PATH: on the mesh machine the volume is here; the worker gets only the files that travel (the stand-ins
    # and the archive) - the mesh itself stays in the bucket
    ws = _ws(tmp_path, "bracket")
    whole = _hook(ws)["place_index"]
    made = BF.write_stand_ins(ws)
    assert BF.PLACE_INDEX_FILE in made and BF.PLACE_INDEX_FILE == PI.FILE
    assert BF.PLACE_INDEX_FILE in BF.STAND_INS
    home = tmp_path / "worker"
    home.mkdir()
    for name in (*made, "fea_plan.json", "quality.json"):
        (home / name).write_bytes((ws / name).read_bytes())
    assert not (home / "mesh.msh").exists()
    got = _hook(home)["place_index"]
    assert got["faces"] == whole["faces"]


def test_the_index_is_small_and_quick_on_a_big_face_count():
    # 3000 faces of 2000 triangles each: built once; read by the chat as a dictionary
    rng = np.random.default_rng(1)
    pts = rng.random((20000, 3))
    patches = [(f"Face_{i}", rng.integers(0, 20000, (200, 3)).tolist()) for i in range(1, 3001)]
    t0 = time.perf_counter()
    got = PI.build({"points": pts, "patches": patches}, units="m")
    assert got and len(got["faces"]) == 3000
    assert time.perf_counter() - t0 < 30
    assert len(json.dumps(got)) < 3000 * 900


def test_nothing_that_goes_wrong_costs_the_delivery(tmp_path):
    assert PI.build(None, units="m") is None
    assert PI.build({"points": [[0, 0, 0]], "patches": [("Face_1", [[0, 0, 9]])]}, units="m") is None
    resp: dict = {"patches": []}
    PI.attach(resp, {"points": [], "patches": []}, tmp_path, units="m")
    assert "place_index" not in resp


def test_the_chat_reads_the_delivered_payloads_own_numbers_for_a_picked_hole(tmp_path):
    # the chain end to end: the payload the worker uploads -> the chat's delivered-mesh block for a pick
    import asyncio

    from meshpipeline.application import run_context as RC
    ws = _ws(tmp_path, "plate_holes")
    hole = _round_face(ws, 0.00225)
    # the payload as application/viewer_payload stores it (the hook's response is its `surface`) and reads it back
    payload = json.loads(json.dumps({"engine": "gmsh", "surface": _hook(ws)}, default=str))

    async def read(_job):
        return SimpleNamespace(status=SimpleNamespace(value="succeeded"), final_result={}, completed_at=None,
                               updated_at=None), payload
    got = asyncio.run(RC.for_chat("job-1", reader=read, picked=[{"id": hole, "label": "Face · round Ø4.5 mm"}]))
    at = got["at_the_place_they_picked"]["faces"][hole]
    want = payload["surface"]["place_index"]["faces"][hole]
    assert {k: at[k] for k in want} == want
    assert at["quality"]["scaled_jacobian"]["limit"] > 0 and at["edge_mm"][1] > 0


def test_a_taper_band_carries_the_checks_own_count_and_its_place(tmp_path):
    # PLAN-fea-42: a wall thinning towards an edge - each band's count is fea_checks.measure's own, with where it is
    ws = _ws(tmp_path, "plate_holes")
    top = _flat_face(ws, 0.002)
    side = _side_face(ws, 0.0)
    plan = {"base_size_m": 0.003, "zones": [
        {"id": "B5_1_1", "kind": "taper", "faces": [top, side], "size_m": 0.0003, "reach_m": 0.004,
         "thickness_m": 0.0009, "rule": "PLAN-fea-42", "why": "thins to 0.9 mm"},
        {"id": "B5_1_2", "kind": "taper", "faces": [top, side], "size_m": 0.0005, "reach_m": 0.008,
         "thickness_m": 0.0015, "rule": "PLAN-fea-42", "why": "thins to 1.5 mm"}]}
    (ws / "fea_plan.json").write_text(json.dumps(plan))
    index = _hook(ws)["place_index"]
    rules = fea_checks.measure(_checks_mesh(ws), plan)
    checks = {w["zone"]: w for w in rules["through_wall"]["short"] if w.get("band")}
    bands = {tuple(b["from_edge_mm"]): b for b in index["faces"][top]["bands"]}
    assert set(bands) == {(0.0, 4.0), (4.0, 8.0)}
    assert bands[(0.0, 4.0)]["through_wall"] == pytest.approx(checks["B5_1_1"]["elements"], abs=0.01)
    assert bands[(4.0, 8.0)]["through_wall"] == pytest.approx(checks["B5_1_2"]["elements"], abs=0.01)
    assert bands[(0.0, 4.0)]["edge_with"] == side and bands[(0.0, 4.0)]["at_mm"][1] < 4.0
    from meshpipeline.application import mesh_lookup
    thin = mesh_lookup.overview(index)["thinnest_walls"][0]
    assert thin["through_wall"] == min(b["through_wall"] for b in bands.values()) and "band" in thin["where"]


def test_an_index_that_fails_never_costs_the_view_or_the_stand_ins(tmp_path, monkeypatch):
    # the guard: engines/gmsh/spec._place_index and the try round place_index in bucket_files.write_stand_ins
    ws = _ws(tmp_path, "bracket")

    def broken(*_a, **_k):
        raise RuntimeError("index broke")
    monkeypatch.setattr(PI, "attach", broken)
    monkeypatch.setattr(PI, "write", broken)
    resp = _hook(ws)
    assert resp["patches"] and resp["quality_fields"] and "place_index" not in resp
    made = BF.write_stand_ins(ws)
    assert made == [BF.VIEWER_MESH_FILE, BF.REVIEW_SURFACE_FILE]
    # inside the index itself every failure is a None (build / for_workspace / write), never a raise
    monkeypatch.undo()
    monkeypatch.setattr("meshpipeline.engines.fea_view_quality.behind", broken)
    assert PI.build({"points": [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]], "tets": [[[0, 1, 2, 3]]],
                     "patches": [("Face_1", [[0, 1, 2]])]}, units="m") is None
    assert PI.write(ws, {"points": [], "tets": [[[0, 1, 2, 3]]], "patches": [("Face_1", [[0, 1, 2]])]}) is False


def test_a_wall_of_two_faces_is_counted_as_the_checks_count_it_and_said_with_its_place(tmp_path):
    # dev job 21840e4c (11 Dec): the result's 0.86 was put on "Face 3" by one source and "Face_7" by the index - the
    # wall lies BETWEEN its two faces, counted over both faces' sizes (engines/fea_checks.measure), said as one place
    ws = _ws(tmp_path, "plate_holes")
    top, bottom = _flat_face(ws, 0.002), _flat_face(ws, 0.0)
    hole = _round_face(ws, 0.00225)
    plan = {"base_size_m": 0.003, "zones": [
        {"id": "W1", "kind": "wall", "faces": [top, bottom], "size_m": 0.001, "thickness_m": 0.002, "rule": "PLAN-fea-3"},
        {"id": "H1", "kind": "hole", "faces": [hole], "size_m": 0.001, "radius_m": 0.00225, "rule": "PLAN-fea-4"}]}
    (ws / "fea_plan.json").write_text(json.dumps(plan))
    rules = fea_checks.measure(_checks_mesh(ws), plan)
    (ws / "quality.json").write_text(json.dumps({"fea": {"rules": rules}}))
    idx = _hook(ws)["place_index"]
    (wall,) = idx["walls"]
    checks = {w["zone"]: w for w in rules["through_wall"]["short"]}
    assert wall["faces"] == [top, bottom] and wall["through_wall"] == pytest.approx(checks["W1"]["elements"], abs=0.01)
    assert idx["faces"][top]["through_wall"] == idx["faces"][bottom]["through_wall"] == wall["through_wall"]
    from meshpipeline.application import mesh_lookup
    seen = mesh_lookup.overview(idx)
    assert seen["thinnest_walls"][0]["where"] == f"the wall between {top} and {bottom}"
    # the result's whole-mesh figure carries its place in the same row
    assert seen["through_wall_whole_mesh"]["min"] == rules["through_wall"]["min"]
    assert seen["through_wall_whole_mesh"]["where"] == f"the wall between {top} and {bottom}"
    # a hole: the checks' count and the element edges counted round each rim; measured and planned sizes apart
    (rnd,) = idx["round_places"]
    spot = rules["hot_spots"]["short"][0] if rules["hot_spots"]["short"] else None
    if spot:
        assert rnd["per_quarter_turn"] == pytest.approx(spot["per_quarter_turn"], abs=0.01)
    assert len(rnd["rim_edges"]) == 2 and all(n >= 6 for n in rnd["rim_edges"])
    # (the checks' count is circumference over the median edge; the rim count is what the eye counts - both carried)
    assert rnd["measured_size_mm"] == idx["faces"][hole]["measured_size_mm"] and rnd["planned_size_mm"] == 1.0
    assert idx["faces"][hole]["planned"][0]["planned_size_mm"] == 1.0
    holes = mesh_lookup.look(idx, {"kind": "hole"})["by_kind"]
    assert holes["places"][0]["rim_edges"] == rnd["rim_edges"]
