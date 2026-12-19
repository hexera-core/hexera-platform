# Responsibility: Verify that a study build gets the same surface facts as a pipeline job's build (18 Dec): the
#   worker's delivered mesh laid into a job-shaped workspace and measured by the engine's own viewer hook (package 03's
#   measures), so a CFD study's layer-cover or y+ check can pass; a build with no mesh reads not measured.
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

pytest.importorskip("meshpipeline.contracts.workspace")

from meshpipeline.application import study_service as SS  # noqa: E402
from meshpipeline.application import study_workers as SW  # noqa: E402

SID = "44444444-4444-4444-8444-444444444444"

BOUNDARY = """FoamFile
{
    version     2.0;
    format      ascii;
    class       polyBoundaryMesh;
    object      boundary;
}
// * * * //
2
(
    body
    {
        type            wall;
        nFaces          120;
        startFace       900;
    }
    farfield
    {
        type            patch;
        nFaces          60;
        startFace       1020;
    }
)
"""


def _case(root: Path) -> Path:
    """A hex core build's case as the route leaves it: the polyMesh, its quality, the spec and the flow."""
    case = root / "builds" / "b2" / "case"
    pm = case / "constant" / "polyMesh"
    pm.mkdir(parents=True)
    (pm / "boundary").write_text(BOUNDARY)
    (case / "mesh_quality.json").write_text(json.dumps({"cells": 812_000, "layers_requested": 8}))
    (case / "bodyfit_spec.json").write_text(json.dumps({"far_name": "farfield", "wall_visc_m": 1.5e-5}))
    (case / "flow_topology").write_text("external\n")
    return pm


def test_a_cfd_build_is_measured_by_the_hex_core_s_own_viewer_hook_on_a_job_shaped_workspace(tmp_path, monkeypatch):
    from meshpipeline.engines import registry
    pm = _case(tmp_path)
    seen: dict = {}

    def hook(ws, *, roles, units, skip_names=()):
        ws = Path(ws)
        seen["roles"], seen["units"] = roles, units
        seen["manifest"] = json.loads((ws / "mesh_manifest.json").read_text())
        seen["files"] = sorted(p.name for p in ws.iterdir())
        return {"quality_fields": {"summary": {"layer_cover_pct": 96.5, "y_plus_est_max": 1.2,
                                               "cells_across_min": 14, "cad_gap_max_mm": 0.21,
                                               "size_min_mm": None}}}

    class Spec:
        viewer_surface = staticmethod(hook)
    monkeypatch.setattr(registry, "get_spec", lambda name: Spec() if name == SW.CFD_VIEWER else None)
    facts = SW.measure_delivered(tmp_path, pm, {"controls": [{"op": "layers", "count": 8}]}, "b2", route=None)
    assert facts == {"layer_cover_pct": 96.5, "y_plus_est_max": 1.2, "cells_across_min": 14, "cad_gap_max_mm": 0.21}
    assert seen["roles"] == {"body": "wall", "farfield": "farfield"} and seen["units"] == "m"
    m = seen["manifest"]
    assert m["flow_topology"] == "external" and m["quality"]["layers_requested"] == 8 and m["cell_count"] == 812_000
    assert {"constant", "mesh_quality.json", "bodyfit_spec.json", "mesh_manifest.json"} <= set(seen["files"])
    q = json.loads((pm.parent.parent / "mesh_quality.json").read_text())
    assert "engineer" not in json.dumps(q), "the build's own case is never written"
    assert not (tmp_path / "_measure").exists()


def test_the_user_s_named_patches_win_over_the_mesh_s_own_types(tmp_path):
    pm = _case(tmp_path)
    ws = pm.parent.parent
    roles = SW.patch_roles(ws, {"intake_patches": [{"name": "farfield", "type": "inlet"}]})
    assert roles == {"body": "wall", "farfield": "inlet"}


def test_a_measure_that_fails_is_no_fact_and_never_ends_the_build(tmp_path, monkeypatch):
    from meshpipeline.engines import registry

    class Spec:
        @staticmethod
        def viewer_surface(ws, **k):
            raise RuntimeError("no faces file")
    monkeypatch.setattr(registry, "get_spec", lambda name: Spec())
    assert SW.measure_delivered(tmp_path, _case(tmp_path), {}, "b2", route=None) == {}


# ----------------------------------------------------------------------------------------- the checks read them
@pytest.fixture
def eng(fake_ledger):
    SS.reset()
    SS.use_memory()
    started: list[tuple[str, int]] = []
    t = {"now": datetime(2026, 12, 18, 9, 0, tzinfo=UTC)}

    def clock() -> datetime:
        t["now"] += timedelta(seconds=1)
        return t["now"]
    SS.configure(pusher=lambda *a: None, hooks=lambda *a: None,
                 starter=lambda study_id, build: started.append((study_id, build)),
                 owner=lambda sid: ("u1", None), history=lambda engine, purpose: None, pool=16, clock=clock)
    outcomes: dict[int, dict] = {}
    old = SW.use_runner(lambda *, study, build, round_n, brief, doing: dict(outcomes[build]))
    yield fake_ledger, started, outcomes
    SW.use_runner(old)
    SS.reset()


def test_a_layer_cover_check_passes_when_measured_and_reads_not_measured_with_no_mesh(eng):
    ledger, started, outcomes = eng
    ledger.set_part_checks(SID, [{"name": "Layer cover", "field": "layer_cover_pct", "op": ">=", "limit": 90}])
    st = SS.create_study(SID, kind="study", name="Layers", aim={"field": "layer_cover_pct", "better": "high"},
                         limits=[], vary=[{"field": "first_layer_mm", "from": 0.01, "to": 0.05}],
                         worker_mode="as_set", plan="Two.", budget_builds=2, card_numbers=["layer_cover_pct"])
    SS.start_round(st.id, why="Two.", briefs=[{"commands": [{"op": "layers", "count": 8, "first_mm": 0.02}]},
                                              {"commands": [{"op": "layers", "count": 8, "first_mm": 0.04}]}])
    (_, b1), (_, b2) = started
    # b1: the hex core case was measured (measure_delivered's facts are in the runner's facts); b2: no mesh
    outcomes[b1] = {"status": "passed", "engine": "bodyfit",
                    "facts": {"cells": 812_000, "layer_cover_pct": 96.5, "y_plus_est_max": 1.2}}
    outcomes[b2] = {"status": "not_delivered", "facts": {}, "reason": "The mesher stopped."}
    SW.run_worker(st.id, b1)
    SW.run_worker(st.id, b2)
    one, two = ledger.get_build(SID, b1), ledger.get_build(SID, b2)
    assert one.facts["layer_cover_pct"] == 96.5
    assert [(c.field, c.result) for c in one.checks] == [("layer_cover_pct", "passed")]
    assert [(c.field, c.result) for c in two.checks] == [("layer_cover_pct", "not_measured")]


# ------------------------------------------------------------------------------------------ a real FEA build
def test_a_real_fea_build_gets_the_distance_to_the_cad_and_the_sizes(tmp_path):
    pytest.importorskip("gmsh")
    from tests.unit.engineer import synthetic_parts as SP

    from meshpipeline.engineer.routes.gmsh_fea import GmshFea

    cad = SP.bracket_with_holes(tmp_path)
    route = GmshFea(cad, 1.0)
    root = tmp_path / "w"
    route.scene(root)
    res = route.build(root, "b1", [{"id": "C1", "op": "size", "where": ["all"], "size_mm": 6}])
    assert res.ok, res.error
    facts = SW.measure_delivered(root, root / "builds" / "b1" / "mesh.msh", {"controls": []}, "b1", route)
    assert {"size_min_mm", "size_median_mm", "size_max_mm", "cad_gap_max_mm"} <= set(facts), facts
    assert 0 <= facts["cad_gap_max_mm"] < 6.0
    assert "layer_cover_pct" not in facts and "y_plus_est_max" not in facts      # CFD facts: absent on FEA


# ------------------------------------------------------------------------------------- a part read from triangles
def test_a_study_build_from_a_triangle_file_is_measured_against_its_surface(tmp_path):
    """19 Dec: a study build from a triangle file read its distance to the input "not measured" (_stage_brep skips
    triangles). A real FEA build from an STL now gets it, as a job does."""
    pytest.importorskip("gmsh")
    import gmsh
    from tests.unit.engineer import synthetic_parts as SP

    from meshpipeline.engineer.routes.gmsh_fea import GmshFea

    cad = SP.bracket_with_holes(tmp_path)
    stl = tmp_path / "bracket.stl"
    gmsh.initialize(["-noenv"], interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.importShapes(str(cad))
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 2.0)
        gmsh.model.mesh.generate(2)
        gmsh.write(str(stl))
    finally:
        gmsh.finalize()
    route = GmshFea(stl, 1.0)
    root = tmp_path / "w"
    route.scene(root)
    res = route.build(root, "b1", [{"id": "C1", "op": "size", "where": ["all"], "size_mm": 6}])
    assert res.ok, res.error
    facts = SW.measure_delivered(root, root / "builds" / "b1" / "mesh.msh", {"controls": []}, "b1", route)
    assert "cad_gap_max_mm" in facts and 0 <= facts["cad_gap_max_mm"] < 6.0, facts


def test_the_route_s_own_staging_is_laid_beside_a_cfd_build(tmp_path):
    from types import SimpleNamespace

    from meshpipeline.cad.stl_io import write_stl_binary
    from meshpipeline.cad.triangle_solid import read_triangles
    base = tmp_path / "staged"
    (base / "_internal_stls").mkdir(parents=True)
    tri = [[[0.0, 0.0, 0.0], [0.01, 0.0, 0.0], [0.0, 0.01, 0.0]]]
    for f in ("input.stl", "fluid_boundary.stl", "_internal_stls/wall.stl"):
        write_stl_binary(base / f, tri)
    ws = tmp_path / "ws"
    ws.mkdir()
    SW._stage_reference(ws, SimpleNamespace(base=str(base), cad=str(tmp_path / "none.step"), k=1.0))
    assert (ws / "input.stl").exists() and (ws / "fluid_boundary.stl").exists()
    assert (ws / "_internal_stls" / "wall.stl").exists()
    # no staging: a part read from triangles (millimetres here) is laid in metres
    mm = tmp_path / "part.stl"
    write_stl_binary(mm, [[[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 10.0, 0.0]]])
    ws2 = tmp_path / "ws2"
    ws2.mkdir()
    SW._stage_reference(ws2, SimpleNamespace(base="", cad=str(mm), k=1.0))
    assert abs(float(read_triangles(ws2 / "input.stl").max()) - 0.01) < 1e-9
    # nothing to lay: nothing written, never an error
    ws3 = tmp_path / "ws3"
    ws3.mkdir()
    SW._stage_reference(ws3, SimpleNamespace(base="", cad="", k=1.0))
    assert not any(ws3.iterdir())
