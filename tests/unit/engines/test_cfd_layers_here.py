# Responsibility: Verify CFDREQ-64/65 (engines/cfd_layers_here): boundary layers typed with faces picked are read for those faces (never every wall), the staged wall is split on them into a region of its own with its own count on snappyHexMesh (outside and inside a part) and cfMesh, folded back into the wall after meshing, told as the nearest on the meshers with one stack for every wall, steered to the meshers that take them, and judged on the built mesh.
# Boundaries: requirement sets, one box's face map and staged surfaces built in the test (numpy, pyvista); the dictionaries are rendered, no mesher runs (the real meshes are the lab's proof).
from __future__ import annotations

import json

import numpy as np
import pytest

from meshpipeline.cad import face_map as FM
from meshpipeline.cad.stl_io import read_stl_solids
from meshpipeline.engines import cfd_layers_here as LH
from meshpipeline.engines import cfd_picked as CP
from meshpipeline.engines import cfd_requirements as CR
from meshpipeline.engines import mesh_requirements as MR

#: the staged surface's box (metres) of the 40 x 20 x 10 mm box below
LO, HI = (0.0, 0.0, 0.0), (0.04, 0.02, 0.01)


def _box_map() -> FM.FaceMap:
    """The model's face map: a 40 x 20 x 10 mm box, its six sides (two triangles each)."""
    v = np.array([[0, 0, 0], [40, 0, 0], [40, 20, 0], [0, 20, 0], [0, 0, 10], [40, 0, 10], [40, 20, 10], [0, 20, 10]],
                 float)
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (2, 3, 7, 6), (1, 2, 6, 5), (0, 4, 7, 3)]
    tris = [[v[a], v[b], v[c]] for q in quads for a, b, c in ((q[0], q[1], q[2]), (q[0], q[2], q[3]))]
    return FM.from_triangles(tris, scale_to_m=0.001)


def _face(fm: FM.FaceMap, axis: int = 2) -> dict:
    k = int(np.argmax(fm.centroid_m[:, axis]))
    return {"id": fm.names[k], "label": FM.label(fm, k), "sig": FM.signature(fm, k)}


def _read(layers: list[dict] | None = None, quote: str = "") -> tuple[dict, list[str]]:
    args = json.dumps({"stated_unit": "none", "sizes": [], "counts": [], "layers": layers or [], "physics": [],
                       "element_kind": [], "limits": [], "other": [], "local": []})
    req, dropped, na = MR.check(args, quote, route="flow")
    assert not dropped, dropped
    return req, na


def _staged_box(path, level: int = 4, solid: str | None = None):
    """The staged wall: a box tessellated finer than the face map; `solid`: written as one named ASCII solid (as
    cfMesh's prepare_surface writes geom.stl), else as snappy stages it (binary, no name)."""
    import pyvista as pv
    path.parent.mkdir(parents=True, exist_ok=True)
    box = pv.Box(bounds=(LO[0], HI[0], LO[1], HI[1], LO[2], HI[2]), level=level).triangulate()
    if solid is None:
        box.save(str(path))
        return
    from meshpipeline.cad.ingest.surface import write_ascii_solids
    write_ascii_solids(path, {solid: np.asarray(box.points)[np.asarray(box.faces).reshape(-1, 4)[:, 1:]]})


def _ready(ws, req: dict, fm: FM.FaceMap) -> None:
    """The reading kept beside the case and the picked faces resolved, as read_for_attempt leaves them."""
    ws.mkdir(parents=True, exist_ok=True)
    CP.resolve(ws, req, "", surface=CP.face_map_surface(fm, 1.0))
    MR.write(ws, MR.section("used", requirements=req))


# -- the reading --------------------------------------------------------------------------------------------------

def test_layers_typed_with_a_pick_are_for_those_faces_never_every_wall():
    fm = _box_map()
    face = _face(fm)
    req, na = _read([{"what": "count", "value": 5, "unit": "none", "quote": "5 wall layers here"}], "5 wall layers here")
    assert req["layers"]["count"] == 5
    na = LH.scope(req, [{"text": "5 wall layers here", "faces": [face]}], na)
    assert req["layers"]["count"] is None                       # the rest of the wall keeps the plan's own count
    (e,) = req[LH.KEY]
    assert e["count"] == 5 and e["faces"] == [face["id"]] and e["rule"] == LH.RULE_BUILT and not e["only"]
    row = next(r for r in req["rows"] if r["id"] == e["id"])
    assert row["field"] == LH.FIELD and row["asked"].startswith("5 boundary layers on the face you picked")
    assert not MR.is_empty(req)


def test_words_of_layers_with_a_pick_and_no_number_are_an_ask_too():
    face = _face(_box_map())
    for words, count, only in (("no layers here", 0, False), ("add wall layers on these faces", None, False),
                               ("put 4 prism layers on this face only", 4, True)):
        req, _na = _read(quote=words)
        left = LH.scope(req, [{"text": words, "faces": [face]}], [words])
        (e,) = req[LH.KEY]
        assert (e["count"], e["only"]) == (count, only), words
        assert left == []                                       # never also told "not applied"
        assert any(r["field"] == LH.FIELD for r in req["rows"])


def test_whole_mesh_words_and_notes_without_picks_stay_the_whole_mesh():
    face = _face(_box_map())
    req, na = _read([{"what": "count", "value": 5, "unit": "none", "quote": "5 layers everywhere"}],
                    "5 layers everywhere")
    LH.scope(req, [{"text": "5 layers everywhere", "faces": [face]}], na)
    assert req["layers"]["count"] == 5 and LH.KEY not in req
    req, na = _read([{"what": "count", "value": 5, "unit": "none", "quote": "5 wall layers"}], "5 wall layers")
    LH.scope(req, [{"text": "5 wall layers"}], na)
    assert req["layers"]["count"] == 5 and LH.KEY not in req


def test_a_layer_height_typed_with_a_pick_is_the_nearest_on_snappy():
    face = _face(_box_map())
    req, na = _read([{"what": "first_height", "value": 0.05, "unit": "mm", "quote": "first layer 0.05 mm here"}],
                    "first layer 0.05 mm here")
    LH.scope(req, [{"text": "first layer 0.05 mm here", "faces": [face]}], na)
    assert req["layers"]["first_mm"] is None
    ask = CR.Ask(req, "snappy")
    LH.tell_heights(ask)
    (e,) = req[LH.KEY]
    assert ask.rows[e["id"]]["status"] == "nearest"


# -- the split ----------------------------------------------------------------------------------------------------

def test_the_split_takes_the_triangles_on_the_picked_face_and_no_other(tmp_path):
    import pyvista as pv
    box = pv.Box(bounds=(LO[0], HI[0], LO[1], HI[1], LO[2], HI[2]), level=6).triangulate()
    T = np.asarray(box.points)[np.asarray(box.faces).reshape(-1, 4)[:, 1:]]
    fm = _box_map()
    k = int(np.argmax(fm.centroid_m[:, 2]))
    P = np.asarray(fm.xyz, dtype=float)[np.asarray(fm.tris)[np.asarray(fm.label) == k]]
    out, sp = LH.split({"body": T}, [("r1", P)])
    top = np.isclose(T[:, :, 2], HI[2]).all(axis=1)
    assert sp.source == {"body_lay1": "body"} and sp.by_entry == {"r1": ["body_lay1"]}
    assert len(out["body_lay1"]) == int(top.sum()) and len(out["body"]) == int((~top).sum())
    assert sp.areas["body_lay1"] == pytest.approx(0.04 * 0.02, rel=1e-6)


def test_a_big_face_of_two_triangles_is_sampled_as_finely_as_a_small_one():
    """A real bug on the duct: a 300 mm CAD face of two triangles was sampled every 1.5 mm, so the measure found 475 of
    its 8,000 mesh faces."""
    from scipy.spatial import cKDTree
    P = np.array([[[0, 0, 0], [0.3, 0, 0], [0.3, 0.06, 0]], [[0, 0, 0], [0.3, 0.06, 0], [0, 0.06, 0]]], float)
    pts, nrm = LH._samples(P, 0.0005)
    g = np.stack(np.meshgrid(np.linspace(0, 0.3, 301), np.linspace(0, 0.06, 61), [0.0]), -1).reshape(-1, 3)
    d, _ = cKDTree(pts).query(g)
    assert d.max() <= 0.0005 and np.allclose(np.abs(nrm[:, 2]), 1.0)


def _snappy_case(ws, req: dict, fm: FM.FaceMap, n_layers: int = 3) -> str:
    from meshpipeline.engines.snappy import snappy_runner as R
    _ready(ws, req, fm)
    (ws / "system").mkdir(parents=True, exist_ok=True)
    _staged_box(ws / "constant" / "triSurface" / "body.stl")
    (ws / "system" / "surfaceFeatureExtractDict").write_text(R._feature_extract_dict("body.stl", 150.0))
    ext = [h - a for a, h in zip(LO, HI, strict=True)]
    analysis = {"bbox_min": list(LO), "bbox_max": list(HI), "L": max(ext), "extent": ext,
                "surface_area": 2.0 * (ext[0] * ext[1] + ext[1] * ext[2] + ext[0] * ext[2])}
    rec = {"base_cell": 0.008, "surface_level": [3, 3], "feature_level": 4, "afford_level": 5,
           "distance_bands": [(0.01, 3), (0.03, 2)], "resolve_feature_angle": 30.0}
    R.render_snappy_case(ws, surface_name="body", feature_file="body.eMesh", analysis=analysis, recommendation=rec,
                         domain_min=[-0.2, -0.2, -0.2], domain_max=[0.3, 0.2, 0.2],
                         strategy={"n_layers": n_layers, "max_cells": 2_000_000}, class_regions=False,
                         requirements=CR.Ask.of(ws, "snappy"))
    return (ws / "system" / "snappyHexMeshDict").read_text()


def _picked_req(words: str, layers: list[dict] | None, face: dict) -> dict:
    req, na = _read(layers, words)
    LH.scope(req, [{"text": words, "faces": [face]}], na)
    return req


def test_snappy_outside_a_body_gives_the_picked_face_its_own_count_and_folds_it_back(tmp_path):
    fm = _box_map()
    req = _picked_req("5 wall layers here", [{"what": "count", "value": 5, "unit": "none",
                                               "quote": "5 wall layers here"}], _face(fm))
    ws = tmp_path / "a"
    shm = _snappy_case(ws, req, fm)
    assert 'file "layers_here/body.stl"' in shm
    assert "body { nSurfaceLayers 3; }" in shm and "body_lay1 { nSurfaceLayers 5; }" in shm
    assert "addLayers true" in shm
    # the review surface and the feature edges stay the uncut wall's; the split surface names both regions
    assert list(read_stl_solids(ws / "constant" / "triSurface" / "body.stl")) == ["body"]
    assert set(read_stl_solids(ws / "constant" / "triSurface" / "layers_here" / "body.stl")) == {"body", "body_lay1"}
    cp = (ws / "system" / "createPatchDict").read_text()
    assert "name body;" in cp and "patches (body body_lay1)" in cp
    plan = json.loads((ws / CR.PLAN_FILE).read_text())["rows"]
    (e,) = req[LH.KEY]
    assert plan[e["id"]]["status"] == "applied" and plan[e["id"]]["count"] == 5 and plan[e["id"]]["rest"] == 3
    assert plan[e["id"]]["picked"] == "picked_1"


def test_snappy_no_layers_here_and_layers_only_here(tmp_path):
    fm = _box_map()
    shm = _snappy_case(tmp_path / "none", _picked_req("no layers here", None, _face(fm)), fm)
    assert "body_lay1 { nSurfaceLayers 0; }" in shm and "body { nSurfaceLayers 3; }" in shm
    shm = _snappy_case(tmp_path / "only", _picked_req("6 layers only on this face", None, _face(fm)), fm, n_layers=0)
    assert "body_lay1 { nSurfaceLayers 6; }" in shm and "body { nSurfaceLayers 0; }" in shm
    assert "addLayers true" in shm


def test_snappy_with_nothing_picked_writes_the_case_it_always_did(tmp_path):
    fm = _box_map()
    req, _na = _read([{"what": "count", "value": 5, "unit": "none", "quote": "5 wall layers"}], "5 wall layers")
    shm = _snappy_case(tmp_path / "w", req, fm)
    assert "layers_here" not in shm and "body { nSurfaceLayers" in shm and "_lay" not in shm
    assert not (tmp_path / "w" / "system" / "createPatchDict").exists()


def test_a_face_that_is_not_on_the_staged_wall_is_told_never_every_wall(tmp_path):
    fm = _box_map()
    face = _face(fm)
    moved = {**face, "sig": {**face["sig"], "centroid_m": [0.001, 0.001, 0.0]}}      # not the face picked
    req = _picked_req("5 wall layers here", None, moved)
    ws = tmp_path / "g"
    shm = _snappy_case(ws, req, fm)
    assert "_lay" not in shm
    (e,) = req[LH.KEY]
    plan = json.loads((ws / CR.PLAN_FILE).read_text())["rows"]
    assert plan[e["id"]]["status"] == "not_applied"


def test_snappy_inside_a_part_splits_the_wall_and_folds_it_back(tmp_path):
    from meshpipeline.engines.snappy.snappy_runner import render_internal_case
    fm = _box_map()
    req = _picked_req("8 layers on this face", None, _face(fm))
    ws = tmp_path / "i"
    _ready(ws, req, fm)
    (ws / "system").mkdir(parents=True, exist_ok=True)
    _staged_box(ws / "constant" / "triSurface" / "wall.stl")
    names = {"wall": "wall", "inlet": "inlet", "outlet": "outlet"}
    render_internal_case(ws, names=names, features={k: f"{v}.eMesh" for k, v in names.items()},
                         interior_point=[0.02, 0.01, 0.005], bbox_min=list(LO), bbox_max=list(HI),
                         base_cell=0.004, surface_level=2, feature_level=3, n_layers=3, wall_key="wall",
                         requirements=CR.Ask.of(ws, "snappy"))
    shm = (ws / "system" / "snappyHexMeshDict").read_text()
    assert 'wall.stl { type triSurfaceMesh; file "layers_here/wall.stl"; name wall; regions {' in shm
    assert "wall { nSurfaceLayers 3; } wall_lay1 { nSurfaceLayers 8; }" in shm
    assert "patches (wall wall_lay1)" in (ws / "system" / "createPatchDict").read_text()


def test_cfmesh_cuts_geom_stl_and_writes_the_picked_patch_its_own_layers(tmp_path):
    from meshpipeline.engines.cfmesh import cfmesh_runner as C
    fm = _box_map()
    req = _picked_req("5 wall layers here", [{"what": "count", "value": 5, "unit": "none",
                                               "quote": "5 wall layers here"}], _face(fm))
    ws = tmp_path / "c"
    _ready(ws, req, fm)
    _staged_box(ws / "geom.stl", solid="body")
    C._split_picked_layers(ws, ws / "geom.stl", walls=["body"], names=["body"], box=(list(LO), list(HI)))
    assert set(read_stl_solids(ws / "geom.stl")) == {"body", "body_lay1"}
    C.render_cfmesh_case(ws, surface_file="geom.fms", wall_patch="body",
                         patches=[{"name": "body", "type": "wall"}, {"name": "farfield", "type": "patch"}],
                         body_bbox=(list(LO), list(HI)), L=0.04, domain_min=[-0.2, -0.2, -0.2],
                         domain_max=[0.3, 0.2, 0.2], strategy={"n_layers": 3})
    md = (ws / "system" / "meshDict").read_text()
    assert "body\n        { nLayers 3;" in md and "body_lay1\n        { nLayers 5;" in md
    assert "allowedDiscontinuity 1;" in md and "body_lay1 { newName body_lay1; type wall; }" in md
    assert "patches (body body_lay1)" in (ws / "system" / "createPatchDict").read_text()
    assert LH.folds(ws)
    (e,) = req[LH.KEY]
    assert json.loads((ws / CR.PLAN_FILE).read_text())["rows"][e["id"]]["status"] == "applied"
    # once folded back, the review surface draws the picked patch as the wall
    (ws / "constant" / "polyMesh").mkdir(parents=True)
    (ws / "constant" / "polyMesh" / "boundary").write_text(
        "2\n(\nbody\n{\n type wall;\n nFaces 10;\n startFace 0;\n}\nfarfield\n{\n type patch;\n nFaces 4;\n "
        "startFace 10;\n}\n)\n")
    solids = LH.fold_review(ws, read_stl_solids(ws / "geom.stl"))
    assert set(solids) == {"body"}


# -- the meshers with one stack, the steer, the measure ------------------------------------------------------------

def test_meshers_with_one_stack_tell_the_nearest_and_the_steer_knows_it():
    req = {"rows": [{"id": "lh1", "field": LH.FIELD, "asked": "5 boundary layers on the face you picked"}],
           LH.KEY: [{"id": "lh1", "what": "count", "count": 5, "faces": ["Face_1"]}]}
    for engine, status in (("bodyfit", "nearest"), ("gmsh", "not_applied")):
        assert LH.not_built(engine)["status"] == status
    assert CR._cannot("bodyfit", LH.FIELD) and not CR._cannot("snappy", LH.FIELD) and not CR._cannot("cfmesh", LH.FIELD)
    ask = CR.Ask(req, "bodyfit")
    assert ask.rows == {}
    assert LH.not_built("bodyfit")["built"].startswith("this mesher sets one layer stack for every wall")


def test_the_row_is_met_only_on_the_layers_measured_there(tmp_path, monkeypatch):
    req = {LH.KEY: [{"id": "lh1", "what": "count", "count": 5, "faces": ["Face_1"], "where": "the face you picked"}]}
    row = {"id": "lh1"}
    p = {"status": "applied", "picked": "picked_1", "count": 5}
    monkeypatch.setattr(LH, "measure", lambda *a, **k: {"faces": 40, "median": 5, "full_share": 0.81,
                                                        "any_share": 0.95, "rest_median": 3, "rest_any_share": 0.9})
    got = LH.report_row(tmp_path, req, row, p)
    assert got["met"] is True and "5 layers on the face you picked (median); all 5 on 81%" in got["delivered"]
    monkeypatch.setattr(LH, "measure", lambda *a, **k: {"faces": 40, "median": 2, "full_share": 0.1,
                                                        "any_share": 0.6, "rest_median": 3, "rest_any_share": 0.9})
    got = LH.report_row(tmp_path, req, row, p)
    assert got["met"] is False and got["delivered"].startswith("not fully met")
    monkeypatch.setattr(LH, "measure", lambda *a, **k: {"faces": 0})
    got = LH.report_row(tmp_path, req, row, p)
    assert got["applied"] is False and "no wall of the built mesh lies on" in got["delivered"]
    req0 = {LH.KEY: [{"id": "lh1", "what": "count", "count": 0, "faces": ["Face_1"]}]}
    monkeypatch.setattr(LH, "measure", lambda *a, **k: {"faces": 40, "median": 0, "full_share": 0.0,
                                                        "any_share": 0.04, "rest_median": 3, "rest_any_share": 0.9})
    assert LH.report_row(tmp_path, req0, row, {**p, "count": 0})["met"] is True
