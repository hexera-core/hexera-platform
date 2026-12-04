# Responsibility: Pin LAD-cfd-33 - cfMesh's sharp-edge step runs where OpenFOAM is (the mesh machine when the worker
# has none), and a mesh built without its sharp edges says so.
from __future__ import annotations

import subprocess

from meshpipeline.engines.cfmesh import cfmesh_runner as R
from meshpipeline.engines.cfmesh import features as F
from meshpipeline.engines.cfmesh import native as N


def _ws(tmp_path):
    (tmp_path / "geom.stl").write_text("solid wall\nendsolid wall\n")
    (tmp_path / "system").mkdir()
    (tmp_path / "system" / "meshDict").write_text('surfaceFile "geom.stl";\nmaxCellSize 0.1;\n')
    return tmp_path


def _runner(rc: int, calls: list):
    def fake(cmd, cwd=None, **_kw):
        calls.append(" ".join(cmd))
        if rc == 0:
            (R.Path(cwd) / "geom.fms").write_text("fms")
        return subprocess.CompletedProcess(cmd, rc)
    return fake


def test_a_worker_with_no_openfoam_owes_the_step_to_the_mesh_machine(tmp_path, monkeypatch):
    # the worker's image: `source <bashrc>` fails, so the step can never start there (every console run, 4 Dec)
    ws = _ws(tmp_path)
    monkeypatch.setattr(R, "run_guarded", _runner(1, []))
    assert R._to_fms(ws, 30.0, str(tmp_path / "no-openfoam" / "bashrc")) == "geom.stl"
    assert F.read(ws)["state"] == "owed" and F.read(ws)["angle"] == 30.0
    assert F.told(ws) == ""                                            # owed is not failed: nothing to tell yet


def test_the_mesh_machine_runs_the_owed_step_and_meshes_off_its_edge_file(tmp_path, monkeypatch):
    ws = _ws(tmp_path)
    F.write(ws, angle=30.0, state="owed")
    calls: list = []
    monkeypatch.setattr(N, "run_guarded", _runner(0, calls))
    got = F.features_on_the_mesher(ws, bashrc="/opt/openfoam/etc/bashrc")
    assert got["state"] == "done" and any("surfaceFeatureEdges -angle 30 geom.stl geom.fms" in c for c in calls)
    assert 'surfaceFile "geom.fms";' in (ws / "system" / "meshDict").read_text()
    assert F.features_on_the_mesher(ws, bashrc="/x") is None          # done once: never run again


def test_a_step_that_fails_on_the_mesh_machine_too_is_told(tmp_path, monkeypatch):
    ws = _ws(tmp_path)
    F.write(ws, angle=30.0, state="owed")
    monkeypatch.setattr(N, "run_guarded", _runner(1, []))
    assert F.features_on_the_mesher(ws, bashrc="/x")["state"] == "failed"
    assert 'surfaceFile "geom.stl";' in (ws / "system" / "meshDict").read_text()
    told = N._with_told(ws, {"cells": 10}, None)["told"]
    assert told == [F.FAILED_WORDS] and "surfaceFeatureEdges" not in told[0]


def test_a_machine_with_openfoam_whose_step_fails_tells_it_too(tmp_path, monkeypatch):
    ws = _ws(tmp_path)
    bashrc = tmp_path / "bashrc"
    bashrc.write_text("")
    monkeypatch.setattr(R, "run_guarded", _runner(1, []))
    assert R._to_fms(ws, 30.0, str(bashrc)) == "geom.stl"
    assert F.read(ws)["state"] == "failed" and F.told(ws) == F.FAILED_WORDS


def test_a_step_that_ran_records_it(tmp_path, monkeypatch):
    ws = _ws(tmp_path)
    monkeypatch.setattr(R, "run_guarded", _runner(0, []))
    assert R._to_fms(ws, 30.0, "/x/bashrc") == "geom.fms"
    assert F.read(ws)["state"] == "done"
