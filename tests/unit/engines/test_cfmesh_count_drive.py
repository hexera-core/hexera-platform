# Responsibility: Pin PLAN-cfd-11 - cfMesh is driven to the plan's cells off its own first count (one rescale, an
# external flow with no typed size), and a built count outside the band is told with both numbers.
from __future__ import annotations

import json
import subprocess

import pytest

from meshpipeline.engines.cfmesh import budgets as B
from meshpipeline.engines.cfmesh import count_drive as CD
from meshpipeline.engines.cfmesh import native as N
from meshpipeline.sandbox.safe_exec import StoppedByWatch


def _log(octree: int, faces: int) -> str:
    return (f"Creating polyMesh from octree\nMesh has :\n{octree + 7} vertices\n{octree} cells\n"
            f"Finished extracting polyMesh\nChecking for irregular surface connections\nFound {faces} boundary faces \n")


def _md(n_layers: int) -> str:
    return (f'surfaceFile "geom.stl";\nmaxCellSize 0.336;\nlocalRefinement\n{{\n    body {{ cellSize 0.00131381; }}\n}}\n'
            f"boundaryLayers {{ patchBoundaryLayers {{ body {{ nLayers {n_layers}; thicknessRatio 1.2; }} }} }}\n")


@pytest.mark.parametrize("octree, faces, layers, built", [
    (1_636_863, 592_806, 1, 2_240_000),        # notchback: one layer asked, not split
    (2_100_549, 789_634, 3, 5_240_000),        # car with wheels
    (85_000, 20_944, 1, 107_000),              # pipe
])
def test_the_finished_count_is_read_off_the_mesher_first_lines(octree, faces, layers, built):
    got = CD.predict(_log(octree, faces), _md(layers))
    assert got["octree"] == octree and got["wall_faces"] == faces
    assert abs(got["predicted"] / built - 1.0) < 0.03                 # the lab's meshes, within 3%


def test_no_prediction_before_the_wall_faces_are_counted():
    assert CD.predict("Creating polyMesh from octree\n1636863 cells\n", _md(1)) is None
    assert CD.layers_built(_md(1)) == 0 and CD.layers_built(_md(3)) == 3


def test_the_scale_brings_the_prediction_to_the_plan():
    f = CD.factor(2_230_000, 4_085_112)
    assert f == pytest.approx((2_230_000 / 4_085_112) ** 0.5)
    assert CD.factor(1, 1e9) == CD.FACTOR_MIN and CD.factor(1e9, 1) == CD.FACTOR_MAX


def test_a_count_outside_the_band_is_told_with_both_numbers():
    assert CD.told_line(2_240_000, 4_085_112) == \
        "This mesh has 2.2 million cells; the plan was 4.1 million (45% fewer)."
    assert CD.told_line(409_000, 376_068) == ""                       # 9% over: inside the band, nothing said
    assert "more" in CD.told_line(500_000, 376_068)


def _case(ws, flow="external", plan=4_085_112):
    (ws / "system").mkdir(parents=True)
    (ws / "system" / "meshDict").write_text(_md(1))
    (ws / "system" / "run_plan.json").write_text(json.dumps({"estimated_cells": plan}))
    (ws / "flow_topology").write_text(flow)
    return ws


def test_only_an_external_flow_with_no_typed_size_is_driven(tmp_path):
    assert CD.drivable(_case(tmp_path / "a"))
    assert not CD.drivable(_case(tmp_path / "b", flow="internal"))
    typed = _case(tmp_path / "c")
    (typed / "mesh_requirements.json").write_text(json.dumps({"requirements": {"sizes": {"near_wall_mm": 2.0}}}))
    assert not CD.drivable(typed)
    placed = _case(tmp_path / "d")
    (placed / "mesh_requirements.json").write_text(json.dumps({"requirements": {"local": [{"size": 1}]}}))
    assert not CD.drivable(placed)
    # the flow conditions alone (a y+ at 40 m/s) type no size: driven
    flow = _case(tmp_path / "e")
    (flow / "mesh_requirements.json").write_text(json.dumps({"requirements": {
        "sizes": {"global_mm": None, "near_wall_mm": None}, "local": [], "layers": {"y_plus": 50.0}}}))
    assert CD.drivable(flow)


def test_the_mesher_is_stopped_on_its_first_count_and_runs_once_more_scaled(tmp_path, monkeypatch):
    ws = _case(tmp_path / "case")
    runs: list[float] = []
    monkeypatch.setattr(B, "memory_stop", lambda *_a, **_k: None)

    def fake(args, *, cwd=None, stdout=None, watch=None, timeout=None, **_kw):
        # the fake mesher: prints its first count, and the watch is asked as the real runner asks it
        runs.append(float(timeout))
        stdout.write(_log(1_636_863, 592_806))
        stdout.flush()
        why = watch() if watch else None
        if why:
            raise StoppedByWatch(args, why)
        return subprocess.CompletedProcess(args, 1)

    monkeypatch.setattr(N, "run_guarded", fake)
    N._run_cartesian_mesh_local(ws, bashrc="/nowhere/bashrc", timeout=3600)
    assert len(runs) == 2                                              # stopped once, run once more - never a third
    md = (ws / "system" / "meshDict").read_text()
    drive = B.read_record(ws)["count_drive"]
    f = (CD.predict(_log(1_636_863, 592_806), _md(1))["predicted"] / 4_085_112) ** 0.5
    assert drive["factor"] == pytest.approx(f, abs=1e-4)
    assert f"maxCellSize {0.336 * drive['factor']:.6g};" in md         # every size scaled by the one factor
    assert drive["rule"] == "PLAN-cfd-11" and drive["planned"] == 4_085_112


def _typed(ws, target):
    (ws / "mesh_requirements.json").write_text(json.dumps({"requirements": {
        "sizes": {"global_mm": None}, "local": [], "cells": {"target": target, "floor": None, "ceiling": None}}}))
    return ws


def test_a_count_the_user_typed_is_the_count_driven_to_and_told_against(tmp_path, monkeypatch):
    # the lab's wing of 4 Dec 2026: "about 2 million cells" typed, the plan priced 4.77 M, the mesher first read 0.78 M
    ws = _typed(_case(tmp_path / "case", plan=4_774_098), 2_000_000)
    assert CD.goal(ws, 4_774_098) == (2_000_000, True) and CD.drivable(ws)   # a typed count is not a typed size
    assert CD.goal(_case(tmp_path / "plain"), 4_085_112) == (4_085_112, False)
    monkeypatch.setattr(B, "memory_stop", lambda *_a, **_k: None)

    def fake(args, *, stdout=None, watch=None, **_kw):
        stdout.write(_log(596_054, 185_778))
        stdout.flush()
        why = watch() if watch else None
        if why:
            raise StoppedByWatch(args, why)
        return subprocess.CompletedProcess(args, 1)

    monkeypatch.setattr(N, "run_guarded", fake)
    N._run_cartesian_mesh_local(ws, bashrc="/nowhere/bashrc", timeout=3600)
    drive = B.read_record(ws)["count_drive"]
    assert drive["planned"] == 2_000_000 and drive["factor"] == pytest.approx((781_832 / 2_000_000) ** 0.5, abs=1e-4)
    q = N._with_told(ws, {"cells": 3_813_513}, 4_774_098)
    assert q["told"] == ["This mesh has 3.8 million cells; you asked for about 2 million (91% more)."]
    assert q["count_vs_plan"]["planned"] == 2_000_000 and q["count_vs_plan"]["typed"] is True
    assert "told" not in N._with_told(ws, {"cells": 2_100_000}, 4_774_098)   # near the typed count: nothing said


def test_an_internal_flow_is_never_driven_only_told(tmp_path, monkeypatch):
    ws = _case(tmp_path / "case", flow="internal", plan=376_068)
    runs: list = []
    monkeypatch.setattr(B, "memory_stop", lambda *_a, **_k: None)

    def fake(args, *, stdout=None, watch=None, **_kw):
        runs.append(args)
        stdout.write(_log(85_000, 20_944))
        if watch:
            assert watch() is None
        return subprocess.CompletedProcess(args, 1)

    monkeypatch.setattr(N, "run_guarded", fake)
    N._run_cartesian_mesh_local(ws, bashrc="/nowhere/bashrc", timeout=3600)
    assert len(runs) == 1 and "count_drive" not in B.read_record(ws)


def test_the_told_lines_ride_with_the_quality_record(tmp_path):
    ws = _case(tmp_path / "case")
    q = N._with_told(ws, {"cells": 2_240_000}, 4_085_112)
    assert q["told"] == ["This mesh has 2.2 million cells; the plan was 4.1 million (45% fewer)."]
    assert q["count_vs_plan"]["built"] == 2_240_000 and q["count_vs_plan"]["planned"] == 4_085_112
    assert "told" not in N._with_told(ws, {"cells": 4_000_000}, 4_085_112)


def test_the_delivery_says_the_told_lines_beside_the_size():
    from meshpipeline.application import final_result as FR
    fr = FR.FinalResult(schema_version=FR.FINAL_RESULT_SCHEMA_VERSION, job_id="j", owner_id="o",
                        status=FR.TerminalStatus.succeeded, engine="cfmesh", purpose="external_cfd",
                        executor_success=True)
    fr = FR.with_mesh_size(fr, {"cells": 2_240_000, "told": [
        "This mesh has 2.2 million cells; the plan was 4.1 million (45% fewer)."]})
    assert "the plan was 4.1 million (45% fewer)" in FR._mesh_size_line(fr)
