"""LAD-cfd-tmp96 on the engineer's hex core route: a build that reworks areas of its base build's mesh runs the
reworks on the base's case (never a new mesh), each said; a base that cannot be reworked stops the build with the reason
and the ways on, nothing built; the redone areas are the look's first candidates."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from meshpipeline.engineer import picture_set as PS
from meshpipeline.engineer.routes import hexcore as HC
from meshpipeline.engines.bodyfit import local_rework as LR

CONTROLS = [{"id": "c1", "op": "size", "where": ["all"], "size_mm": 5.0}]


def _base(run: Path, controls=CONTROLS) -> Path:
    """A base build b1 as the route leaves it: its job, plan and case (a polyMesh's files), and the run's scene."""
    scene = run / "scene" / "scene.json"
    scene.parent.mkdir(parents=True)
    scene.write_text("{}")
    X = np.array([[0, 0, 0], [10, 0, 0], [0, 10, 0], [10, 10, 0]], float)
    np.savez(scene.with_suffix(".npz"), X=X, T=np.array([[0, 1, 2], [1, 3, 2]]), F=np.array([3, 4]))
    b = run / "builds" / "b1"
    pm = b / "case" / "constant" / "polyMesh"
    pm.mkdir(parents=True)
    for name in ("points", "faces", "owner", "neighbour", "boundary"):
        (pm / name).write_text(name)
    (b / "case" / "log.checkMesh").write_text("old log")
    (b / "case" / "mesh_quality.json").write_text("{}")
    (b / "job.json").write_text(json.dumps({"controls": controls, "scene": str(scene)}))
    (b / "plan.json").write_text(json.dumps({"wall_m": 0.002}))
    return b


def test_tmp96_the_base_case_is_copied_with_the_reworks_and_faces_turned_into_points(tmp_path):
    limits = [{"id": "c4", "op": "quality_limits", "max_non_ortho": 60}]
    _base(tmp_path, CONTROLS + limits)
    out = tmp_path / "builds" / "b2"
    rw = [{"id": "c2", "op": "rework", "base": "b1", "tool": "layers", "where": {"faces": ["F3"]}, "args": {"n": 7}},
          {"id": "c3", "op": "rework", "base": "b1", "tool": "remesh_size",
           "where": {"point": [1, 2, 3], "radius_mm": 4}, "args": {"factor": 0.5}}]
    assert HC.rework_case(tmp_path, out, CONTROLS + limits + rw) == ""
    spec = json.loads((out / "case" / LR.REWORK_FILE).read_text())
    assert spec["base"] == "b1" and spec["limit_deg"] == 60.0
    first, second = spec["reworks"]
    pts = np.asarray(first["wall_points_mm"])
    assert len(pts) and np.all(pts[:, 2] == 0) and np.all(pts[:, 0] + pts[:, 1] <= 10 + 1e-9)   # on face F3 only
    assert first["reach_mm"] == 4.0                       # twice the base's 2 mm wall cells
    assert "wall_points_mm" not in second and second["args"] == {"factor": 0.5}
    assert (out / "case" / "constant" / "polyMesh" / "owner").read_text() == "owner"
    assert not (out / "case" / "log.checkMesh").exists()
    res = json.loads((out / "result.json").read_text())
    assert res["planned"] and res["reworked"] == "b1"


def test_tmp96_a_base_that_cannot_be_reworked_is_said_with_the_ways_on_and_nothing_is_built(tmp_path):
    rw = [{"id": "c2", "op": "rework", "base": "b1", "tool": "improve_quality", "where": {"box": [0, 0, 0, 1, 1, 1]}}]
    out = tmp_path / "builds" / "b2"
    why = HC.rework_case(tmp_path, out, CONTROLS + rw)
    assert "no build b1" in why and "nothing was built" in why and "To go on" in why
    _base(tmp_path)
    changed = [{**CONTROLS[0], "size_mm": 3.0}]
    why = HC.rework_case(tmp_path, out, changed + rw)
    assert "the commands changed since b1" in why and "rework b1" in why and "meshed again" not in why
    assert not (out / "case").exists()


def test_a_refused_rework_stops_the_build_before_any_mesh_is_made(tmp_path, monkeypatch):
    # NODE-2: never a quiet whole remesh from the CAD in place of the rework Opus asked for
    _base(tmp_path)
    ran = []
    monkeypatch.setattr(HC, "run_child", lambda *a, **k: ran.append("child") or (0, "", ""))
    monkeypatch.setattr(HC, "run_case", lambda *a, **k: ran.append("case") or {"rc": 0})
    route = HC.HexCore.__new__(HC.HexCore)
    # `cad` is read through the route's lazy opener (GmshFea.cad): set the file it holds, no opener
    route._cad, route.open_part, route.k, route.threads, route.base, route.state = "", None, 1.0, 1, "", {}
    route.job_id = "j"
    rw = [{"id": "c2", "op": "rework", "base": "b1", "tool": "layers", "where": {"faces": ["F3"]}}]
    r = route.build(tmp_path, "b2", [{**CONTROLS[0], "size_mm": 3.0}] + rw)
    assert not r.ok and ran == [] and "nothing was built" in r.error
    assert [(a["id"], a["done"]) for a in r.applied] == [("c2", False)]


def test_tmp96_the_rows_from_the_mesh_machine_reach_the_build(tmp_path):
    out = tmp_path / "b2"
    (out / "case").mkdir(parents=True)
    (out / "result.json").write_text(json.dumps({"applied": [{"id": "c1", "op": "size", "done": True}]}))
    views = [{"what": "the whole redone area", "at_mm": [1, 2, 3], "radius_mm": 5, "rework": "c2", "tool": "layers"}]
    (out / "case" / LR.RESULTS_FILE).write_text(json.dumps({
        "rows": [{"id": "c2", "op": "rework", "done": True, "note": "7 layers in F3: ...", "record": {"seconds": 3}}],
        "views": views}))
    HC.rework_rows(out)
    res = json.loads((out / "result.json").read_text())
    assert [r["id"] for r in res["applied"]] == ["c1", "c2"] and res["rework_views"] == views


def test_tmp96_the_redone_area_is_the_looks_first_candidate():
    mesh = SimpleNamespace(facts={"reworked_areas": [
        {"what": "the whole redone area", "at_mm": [1, 2, 3], "radius_mm": 9.0, "rework": "c2", "tool": "layers"},
        {"what": "the area's edge at its worst face (58.1 degrees)", "at_mm": [4, 5, 6], "radius_mm": 2.0,
         "rework": "c2", "tool": "layers"}]})
    got = PS.spots(SimpleNamespace(facts={}), mesh, [], {}, fea=False)
    assert [s["kind"] for s in got[:2]] == ["reworked area", "reworked area"]
    assert got[1]["at_mm"] == [4, 5, 6] and "edge" in got[1]["why"]
    # drawn as a cut through the flow mesh at the spot (no wall near: across z)
    assert got[1]["cut"] == {"axis": "z", "at_mm": 6.0, "centre_mm": [4.0, 5.0, 6.0], "radius_mm": 2.0}
    items, _unknown = PS.resolve(SimpleNamespace(facts={}), mesh, ["S2"], got, None)
    assert items[0]["kind"] == "cut"


def test_tmp96_a_cut_at_a_redone_area_by_the_wall_shows_the_layers_in_profile():
    """The nearest wall triangle lies in the x-y plane (normal along z): the cut is across x or y, never z."""
    scene = SimpleNamespace(X=np.array([[0, 0, 0], [10, 0, 0], [0, 10, 0]], float), T=np.array([[0, 1, 2]]))
    c = PS._cut_through(scene, [3.0, 3.0, 0.5], 4.0)
    assert c["axis"] in ("x", "y") and c["centre_mm"] == [3.0, 3.0, 0.5]
