# Responsibility: Verify the hex core uses the job's cores (the founder, 1 Dec): the volume fills on determinism.fill_threads (MESH_GMSH_THREADS=1 for one, at most 32; one for a small fill and for the internal routes' Python-sized fills), the wall on one thread, the cubes' castellation on snappy's ranks through decomposePar / mpirun / reconstructParMesh with a serial run when the parallel one stops.
from __future__ import annotations

from pathlib import Path

from meshpipeline.engines import determinism as det
from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
from meshpipeline.engines.bodyfit import foam_exec as FX
from meshpipeline.engines.bodyfit import hexcore_block as HB


def test_the_fill_is_on_one_thread_by_default_the_same_mesh_every_time(monkeypatch):
    # LAD-cfd-tmp28: the owner's bar (4 Dec) - one thread, whatever the job's cores; MESH_GMSH_THREADS still names a count
    monkeypatch.setattr(det, "_GMSH_THREADS", None)
    monkeypatch.setattr(det, "job_cpus", lambda: 8)
    assert BM.FILL_ONE_THREAD is True
    assert BM._volume_threads() == BM._volume_threads({"estimated_cells": 2_000_000}) == 1
    monkeypatch.setattr(det, "_GMSH_THREADS", 4)
    assert BM._volume_threads() == 4


def test_the_fills_take_the_jobs_cores_and_one_thread_when_pinned(monkeypatch):
    monkeypatch.setattr(BM, "FILL_ONE_THREAD", False)               # the 1 Dec rule, kept behind the switch
    monkeypatch.setattr(det, "_GMSH_THREADS", None)
    monkeypatch.setattr(det, "job_cpus", lambda: 8)
    assert det.fill_threads() == BM._volume_threads() == 8
    monkeypatch.setattr(det, "job_cpus", lambda: 64)
    assert det.fill_threads() == det.MAX_GMSH_THREADS          # past 32 threads the fill was slower (MESH-25)
    monkeypatch.setattr(det, "_GMSH_THREADS", 1)
    assert det.fill_threads() == 1                             # MESH_GMSH_THREADS=1: tests, the same mesh to the byte
    assert BM._wall_threads() == det.GMSH_THREADS == 1         # the wall stays on one thread whatever the cores


def test_a_small_fill_and_a_python_sized_fill_run_on_one_thread(monkeypatch):
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    monkeypatch.setattr(BM, "FILL_ONE_THREAD", False)               # the 1 Dec rule, kept behind the switch
    monkeypatch.setattr(det, "_GMSH_THREADS", None)
    monkeypatch.setattr(det, "job_cpus", lambda: 8)
    # under SMALL_FILL_CELLS planned cells the threads cost more than they save (fillbench, 2 Dec)
    assert det.fill_threads(det.SMALL_FILL_CELLS - 1) == BM._volume_threads({"estimated_cells": 40_000}) == 1
    assert det.fill_threads(det.SMALL_FILL_CELLS) == BM._volume_threads({"estimated_cells": 2_000_000}) == 8
    assert det.fill_threads(None) == det.fill_threads(0) == BM._volume_threads({}) == 8     # not planned: the cores
    # the internal routes size their fill by a Python callback: gmsh's threads queue on Python's lock at every size
    assert det.fill_threads(5_000_000, python_sizes=True) == 1
    seen: dict = {}

    class _G:
        class option:
            @staticmethod
            def setNumber(k, v):
                seen[k] = v

        @staticmethod
        def initialize(**_k):
            pass
    IM._start(_G, volume=True)
    assert seen["General.NumThreads"] == seen["Mesh.MaxNumThreads3D"] == 1
    # a count the setting names is used as named, small fill or not
    monkeypatch.setattr(det, "_GMSH_THREADS", 4)
    assert det.fill_threads(10, python_sizes=True) == 4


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


def test_the_cubes_castellate_on_the_same_ranks_whatever_the_job_has(tmp_path):
    # LAD-cfd-tmp28: the cube core changed with the core count; on CASTELLATE_RANKS ranks it is the same everywhere
    assert HB.CASTELLATE_RANKS == 4
    for job in (2, 8, 32):
        (tmp_path / str(job)).mkdir()
        case = _case(tmp_path / str(job))
        rec: dict = {}
        foam = _Foam()
        assert HB._castellate(case, rec, foam=foam, bashrc="", deadline=1e12, ranks=job) == ""
        assert rec["castellate_ranks"] == 4 and rec["castellate_ranks_job"] == job
        assert "numberOfSubdomains 4;" in (case / "system" / "decomposeParDict").read_text()


def test_the_cubes_castellate_in_parallel_and_fall_back_to_serial(tmp_path, monkeypatch):
    monkeypatch.setattr(HB, "CASTELLATE_RANKS", None)               # the job's ranks, as from 1 Dec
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


def test_threads_and_ranks_come_from_the_plans_machine_never_the_box(monkeypatch):
    # LAD-cfd-tmp73: a 10-CPU lab slot, the 8-vCPU standard machine and a 64-core host give the same counts for a plan
    from meshpipeline.contracts import mesh_machine as MM
    from meshpipeline.engines.bodyfit import runner as RN
    monkeypatch.setattr(det, "_SNAPPY_RANKS", None)
    seen = set()
    for box in (10, 8, 64):
        monkeypatch.setattr(det, "job_cpus", lambda b=box: b)
        monkeypatch.setattr(det, "cpu_quota", lambda b=box: b)
        seen.add((BM.tier_cpus({"estimated_cells": 3_000_000}), RN._snappy_ranks({"estimated_cells": 3_000_000}),
                  BM.tier_cpus({"estimated_cells": 500_000}), RN._snappy_ranks({"estimated_cells": 500_000})))
    assert seen == {(MM.SPEED_MACHINE.cpus, min(MM.SPEED_MACHINE.cpus, 12), MM.CLOUD_RUN_CPUS, MM.CLOUD_RUN_CPUS)}
