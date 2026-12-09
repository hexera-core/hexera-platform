"""SHMESH-130/136b: shell meshes made inside repeatable() read no wall clock; a four-sided face can be laid as a mapped
grid of quads."""
import time

import pytest

from meshpipeline.engines.gmsh import shell_adapter as SA
from meshpipeline.engines.gmsh import shell_quadqs as SQQ


def test_repeatable_ignores_the_outer_stop_and_restores(monkeypatch):
    monkeypatch.setenv(SA.SHELL_END_ENV, str(time.time() + 120.0))
    before = SA._deadline_s()
    assert before < 120.0
    with SA.repeatable(5000.0):
        assert SA._deadline_s() == 5000.0
        assert SQQ.CPU_CLOCK[0]
    assert not SQQ.CPU_CLOCK[0] and not SA._REPEATABLE[0]
    assert abs(SA._deadline_s() - before) < 5.0


def test_mappable_four_sided_face():
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("m")
        gmsh.model.occ.addRectangle(0, 0, 0, 40, 20)
        gmsh.model.occ.addDisk(100, 0, 0, 10, 10)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 5.0)
        gmsh.model.mesh.generate(1)
        assert SQQ._mappable(gmsh, 1)
        assert not SQQ._mappable(gmsh, 2)
    finally:
        gmsh.finalize()


def test_shell_run_process_gets_a_pinned_hash_order(monkeypatch):
    from meshpipeline.engines import determinism as D
    from meshpipeline.engines import fea_driver as FD

    monkeypatch.setenv("PYTHONHASHSEED", "random")
    monkeypatch.setattr(D, "MESH_DETERMINISTIC", True)
    assert FD.shell_env()["PYTHONHASHSEED"] == str(D.PYTHON_HASH_SEED)
    monkeypatch.setattr(D, "MESH_DETERMINISTIC", False)
    assert FD.shell_env()["PYTHONHASHSEED"] == "random"
