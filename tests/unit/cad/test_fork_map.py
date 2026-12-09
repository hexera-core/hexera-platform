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


@pytest.mark.parametrize(("free_gb", "cores", "want"), [(30.0, 32, 16), (30.0, 12, 12), (13.0, 16, 8), (2.0, 16, 1)])
def test_up_to_16_children_as_the_free_memory_allows(monkeypatch, free_gb, cores, want):
    monkeypatch.delenv(fmod.WORKERS_ENV, raising=False)
    monkeypatch.setattr(fmod, "_available_mb", lambda: free_gb * 1024.0)
    monkeypatch.setattr(fmod.os, "cpu_count", lambda: cores)
    assert fmod.workers(1000) == want                       # a 16 GB machine (~13 GB free): about 8
