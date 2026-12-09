# Responsibility: Verify the FORK MAP (cad/fork_map.py): pieces made on several cores come back exactly as one process
# makes them, in order, OpenCASCADE shapes as the type they were; a piece that fails in a worker, or a worker that dies,
# is made again in the parent - never the run's end.
# Boundaries: small shapes built in the test; real forked workers.
from __future__ import annotations

import os

import pytest

pytest.importorskip("OCP.BRepPrimAPI")

from meshpipeline.cad import fork_map as fmod  # noqa: E402


def _box_faces():
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape

    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(BRepPrimAPI_MakeBox(10.0, 20.0, 30.0).Shape(), TopAbs_FACE, m)
    return [m.FindKey(i) for i in range(1, m.Extent() + 1)]


def _area(face) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, g)
    return g.Mass()


def test_values_come_back_in_order_as_one_process_makes_them():
    items = list(range(50))
    got = fmod.fork_map(lambda x: {"x": x, "sq": [x * x, (x, -x)]}, items, n_workers=4)
    assert got == [{"x": x, "sq": [x * x, (x, -x)]} for x in items]


def test_shapes_come_back_as_the_type_they_were_exactly():
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    from OCP.TopoDS import TopoDS, TopoDS_Face

    faces = _box_faces()

    def copy(i):
        f = TopoDS.Face_s(BRepBuilderAPI_Copy(faces[i % len(faces)]).Shape())
        return {"face": f, "both": [f, f], "area": _area(f)}

    got = fmod.fork_map(copy, list(range(12)), n_workers=3)
    for i, g in enumerate(got):
        assert isinstance(g["face"], TopoDS_Face)
        assert _area(g["face"]) == g["area"] == _area(faces[i % len(faces)])
        assert g["both"][0].IsSame(g["both"][1])      # one face given twice stays one face


def test_a_piece_that_fails_in_a_worker_is_made_again_here():
    parent = os.getpid()

    def flaky(x):
        if x == 7 and os.getpid() != parent:
            raise RuntimeError("only in a worker")
        return x + 1

    assert fmod.fork_map(flaky, list(range(30)), n_workers=4) == [x + 1 for x in range(30)]


def test_a_worker_that_dies_has_its_pieces_made_here():
    parent = os.getpid()

    def dies(x):
        if os.getpid() != parent and x == 3:
            os._exit(9)
        return -x

    assert fmod.fork_map(dies, list(range(30)), n_workers=4) == [-x for x in range(30)]


def _tilted_face(i: int):
    # a plane face on a slanted, unrounded direction (reading such a shape back moves the last bit of some numbers)
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

    pln = gp_Pln(gp_Pnt(0.1 * i, 1.0 / 3.0, 2.0 / 7.0), gp_Dir(0.3 + 0.01 * i, 0.7, 0.2 / 3.0))
    return BRepBuilderAPI_MakeFace(pln, -1.0 / 3.0, 5.0 / 7.0, -2.0 / 9.0, 3.0 / 11.0).Face()


def _text(face, path) -> str:
    from OCP.BRepTools import BRepTools

    BRepTools.Write_s(face, str(path))
    return path.read_text()


def test_the_answer_is_the_same_to_the_last_bit_on_one_core_or_many(monkeypatch, tmp_path):
    parent = os.getpid()

    def made(i):
        if i == 5 and os.getpid() != parent:
            raise RuntimeError("made again in the parent")
        return {"face": _tilted_face(i)}

    many = fmod.fork_map(made, list(range(30)), n_workers=3)
    monkeypatch.setenv(fmod.WORKERS_ENV, "1")
    one = fmod.fork_map(made, list(range(30)))
    for i, (a, b) in enumerate(zip(many, one, strict=True)):
        assert _text(a["face"], tmp_path / f"a{i}.brep") == _text(b["face"], tmp_path / f"b{i}.brep")


def test_one_worker_or_few_pieces_make_everything_here(monkeypatch):
    monkeypatch.setenv(fmod.WORKERS_ENV, "1")
    assert fmod.workers(1000) == 1
    monkeypatch.delenv(fmod.WORKERS_ENV)
    assert fmod.workers(fmod.MIN_ITEMS - 1) == 1


@pytest.fixture(autouse=True)
def _pool_on(monkeypatch):
    monkeypatch.setattr(fmod, "_POOL_OFF", {"off": False})


GIB = 2**30


def _container(monkeypatch, tmp_path, *, cpus: float | None, mem_gib: float | None, used_gib: float = 0.5,
               parent_mb: float = 300.0, version: int = 2):
    """A fake container: the host has 32 cores and 128 GB (what /proc says inside one); its cgroup files - or none -
    in tmp_path."""
    real = fmod._read
    monkeypatch.delenv(fmod.WORKERS_ENV, raising=False)
    monkeypatch.delenv(fmod.MEMORY_ENV, raising=False)
    monkeypatch.setattr(fmod, "CGROUP_ROOT", str(tmp_path))
    monkeypatch.setattr(fmod, "_available_mb", lambda: 128 * 1024.0)
    monkeypatch.setattr(fmod, "_cores", lambda: 32)
    monkeypatch.setattr(fmod, "_own_mb", lambda: parent_mb)
    if cpus is None and mem_gib is None:
        own = None                                                    # a sandbox: no cgroup file at all
    elif version == 2:
        own = "0::/"
        (tmp_path / "cpu.max").write_text(f"{int(cpus * 100000)} 100000\n" if cpus else "max 100000\n")
        (tmp_path / "memory.max").write_text(f"{int(mem_gib * GIB)}\n" if mem_gib else "max\n")
        (tmp_path / "memory.current").write_text(f"{int(used_gib * GIB)}\n")
    else:
        own = "5:memory:/\n4:cpu,cpuacct:/"
        (tmp_path / "memory").mkdir()
        (tmp_path / "cpu,cpuacct").mkdir()
        (tmp_path / "memory" / "memory.limit_in_bytes").write_text(f"{int(mem_gib * GIB) if mem_gib else 2**63 - 4096}")
        (tmp_path / "memory" / "memory.usage_in_bytes").write_text(f"{int(used_gib * GIB)}")
        (tmp_path / "cpu,cpuacct" / "cpu.cfs_quota_us").write_text(f"{int(cpus * 100000) if cpus else -1}")
        (tmp_path / "cpu,cpuacct" / "cpu.cfs_period_us").write_text("100000")
    monkeypatch.setattr(fmod, "_read", lambda p: own if p == "/proc/self/cgroup" else real(p))


@pytest.mark.parametrize(("cpus", "mem_gib", "want"), [(2, 4, 2), (4, 8, 4), (8, 32, 8)])
@pytest.mark.parametrize("version", [2, 1])
def test_the_pool_is_sized_by_the_containers_limits_not_the_hosts(monkeypatch, tmp_path, cpus, mem_gib, want, version):
    _container(monkeypatch, tmp_path, cpus=cpus, mem_gib=mem_gib, version=version)
    assert fmod.limits()["cpus"] == cpus
    assert fmod.limits()["free_mb"] == pytest.approx((mem_gib - 0.5) * 1024)
    assert fmod.workers(1000) == want                   # the host's 32 cores / 128 GB never count


@pytest.mark.parametrize(("cpus", "mem_gib", "want"), [(2, 4, 1), (4, 8, 4), (8, 32, 8)])
def test_a_parent_holding_a_big_model_plans_each_child_at_its_own_size(monkeypatch, tmp_path, cpus, mem_gib, want):
    _container(monkeypatch, tmp_path, cpus=cpus, mem_gib=mem_gib, parent_mb=1200.0)
    assert fmod.workers(1000) == want                   # 4 GB: (3.5 GB - 2 GB) / 1.2 GB = 1


def test_no_cgroup_and_no_stated_memory_makes_no_pool(monkeypatch, tmp_path):
    _container(monkeypatch, tmp_path, cpus=None, mem_gib=None)
    assert not fmod.limits()["known"]
    assert fmod.workers(1000) == fmod.UNKNOWN_LIMIT_WORKERS == 1


def test_a_stated_memory_sizes_the_pool_where_no_cgroup_can_be_read(monkeypatch, tmp_path):
    _container(monkeypatch, tmp_path, cpus=None, mem_gib=None)
    monkeypatch.setenv(fmod.MEMORY_ENV, "4096")
    assert fmod.limits()["known"]
    assert fmod.workers(1000) == 4                      # (4096 - 300 MB held - 2048 kept) / 400


def test_a_cgroup_with_no_limit_leaves_the_machine_to_say(monkeypatch, tmp_path):
    _container(monkeypatch, tmp_path, cpus=0, mem_gib=0)  # "max" in both: a VM, nothing set
    assert fmod.limits()["known"]
    assert fmod.workers(1000) == fmod.MAX_WORKERS


def test_a_pool_whose_children_are_all_killed_still_gives_the_answer_and_forks_no_more():
    import signal

    parent = os.getpid()

    def killed(x):
        if os.getpid() != parent:
            os.kill(os.getpid(), signal.SIGKILL)       # as the memory killer does
        return (x, os.getpid())

    got = fmod.fork_map(killed, list(range(30)), n_workers=4)
    assert [v for v, _pid in got] == list(range(30))
    assert {pid for _v, pid in got} == {parent}        # every piece made here
    assert fmod.pool_off()
    assert fmod.workers(1000) == 1
    again = fmod.fork_map(lambda x: (x, os.getpid()), list(range(30)), n_workers=4)
    assert again == [(x, parent) for x in range(30)]   # the second attempt: no pool, no fork
