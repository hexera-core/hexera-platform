# Responsibility: Verify the hex core uses the job's cores (the founder, 1 Dec): the volume fills on determinism.fill_threads (MESH_GMSH_THREADS=1 for one, at most 32), the wall on one thread, the cubes' castellation on snappy's ranks through decomposePar / mpirun / reconstructParMesh with a serial run when the parallel one stops.
from __future__ import annotations

from pathlib import Path

from meshpipeline.engines import determinism as det
from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
from meshpipeline.engines.bodyfit import foam_exec as FX
from meshpipeline.engines.bodyfit import hexcore_block as HB


def test_the_fills_take_the_jobs_cores_and_one_thread_when_pinned(monkeypatch):
    monkeypatch.setattr(det, "_GMSH_THREADS", None)
    monkeypatch.setattr(det, "job_cpus", lambda: 8)
    assert det.fill_threads() == BM._volume_threads() == 8
    monkeypatch.setattr(det, "job_cpus", lambda: 64)
    assert det.fill_threads() == det.MAX_GMSH_THREADS          # past 32 threads the fill was slower (MESH-25)
    monkeypatch.setattr(det, "_GMSH_THREADS", 1)
    assert det.fill_threads() == 1                             # MESH_GMSH_THREADS=1: tests, the same mesh to the byte
    assert BM._wall_threads() == det.GMSH_THREADS == 1         # the wall stays on one thread whatever the cores


class _Foam:
    def __init__(self, fail: str = "") -> None:
        self.cmds: list[str] = []
        self.fail = fail

    def __call__(self, case: Path, cmd: str, log: str, *, bashrc: str, timeout: float) -> int:
        self.cmds.append(cmd.split(" -")[0] if not cmd.startswith("mpirun") else "mpirun " + cmd.split()[-3])
        return 1 if self.fail and cmd.startswith(self.fail) else 0


def _case(tmp_path: Path) -> Path:
    (tmp_path / "system").mkdir()
    (tmp_path / "processor0").mkdir()
    return tmp_path


def test_snappy_runs_on_the_ranks_and_serial_on_one(tmp_path):
    case = _case(tmp_path)
    foam = _Foam()
    assert FX.snappy_on_ranks(case, foam, bashrc="", deadline=1e12, ranks=8) == 0
    assert foam.cmds == ["decomposePar", "mpirun snappyHexMesh", "reconstructParMesh"]
    assert "numberOfSubdomains 8; method scotch;" in (case / "system" / "decomposeParDict").read_text()
    assert not list(case.glob("processor*"))
    foam = _Foam()
    assert FX.snappy_on_ranks(case, foam, bashrc="", deadline=1e12, ranks=1) == 0
    assert foam.cmds == ["snappyHexMesh"]


def test_the_cubes_castellate_in_parallel_and_fall_back_to_serial(tmp_path):
    case = _case(tmp_path)
    rec: dict = {}
    foam = _Foam()
    assert HB._castellate(case, rec, foam=foam, bashrc="", deadline=1e12, ranks=8) == ""
    assert foam.cmds == ["blockMesh", "decomposePar", "mpirun snappyHexMesh", "reconstructParMesh"]
    assert rec["castellate_ranks"] == 8 and "castellate_parallel_failed" not in rec
    # the parallel run stops: the cubes are castellated again serial, from a fresh block, and the record says so
    rec = {}
    foam = _Foam(fail="mpirun")
    assert HB._castellate(case, rec, foam=foam, bashrc="", deadline=1e12, ranks=8) == ""
    assert foam.cmds == ["blockMesh", "decomposePar", "mpirun snappyHexMesh", "blockMesh", "snappyHexMesh"]
    assert rec["castellate_ranks"] == 1 and "8 ranks" in rec["castellate_parallel_failed"]
    # serial stops too: why, in the words build_core always gave
    foam = _Foam(fail="snappyHexMesh")
    assert HB._castellate(case, {}, foam=foam, bashrc="", deadline=1e12, ranks=1) == "snappyHexMesh rc 1"
