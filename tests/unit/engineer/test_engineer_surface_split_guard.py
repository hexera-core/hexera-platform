"""A triangle file is read for Opus without waiting forever (19 Dec, lab: a missile STL's doubled triangle pair sent
gmsh's face split into an endless loop): back-to-back doubled triangles are dropped, and a split that does not finish
in time leaves the part one face of its triangles."""
from __future__ import annotations

import numpy as np

from meshpipeline.engineer import gmsh_facts as GF


def _tet() -> np.ndarray:
    p = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]], float)
    return np.array([p[[0, 2, 1]], p[[0, 1, 3]], p[[1, 2, 3]], p[[0, 3, 2]]])


def test_a_back_to_back_pair_is_dropped_and_a_same_way_copy_is_one():
    tet = _tet()
    sliver = np.array([[[5, 5, 5], [6, 5, 5], [5, 6, 5]], [[6, 5, 5], [5, 5, 5], [5, 6, 5]]], float)
    kept, n = GF.drop_back_to_back(np.concatenate([tet, sliver]))
    assert n == 2 and len(kept) == 4 and GF.closed_surface(kept)
    kept, n = GF.drop_back_to_back(np.concatenate([tet, tet[:1]]))
    assert n == 1 and GF.closed_surface(kept)
    # a rotation of the same corners faces the same way: a copy, not a pair
    kept, n = GF.drop_back_to_back(np.concatenate([tet, tet[:1][:, [1, 2, 0]]]))
    assert n == 1 and len(kept) == 4
    same, n = GF.drop_back_to_back(tet)
    assert n == 0 and same is tet


def test_a_split_that_does_not_finish_in_time_leaves_one_face(tmp_path, monkeypatch):
    import gmsh
    stl = tmp_path / "tet.stl"
    GF._write_stl(stl, _tet() * 10.0)
    monkeypatch.setattr(GF, "splits_in_time", lambda path, limit: False)
    gmsh.initialize(["-noenv"])
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        out = GF.load_surface(gmsh, stl)
        assert "one face" in out["faces_from"] and "within" in out["geometry_note"]
        assert len(gmsh.model.getEntities(2)) == 1
    finally:
        gmsh.finalize()


def _cube() -> np.ndarray:
    c = np.array([[x, y, z] for x in (0, 10) for y in (0, 10) for z in (0, 10)], float)
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    return np.array([c[[q[0], q[1], q[2]]] for q in quads] + [c[[q[0], q[2], q[3]]] for q in quads])


def test_the_split_runs_in_a_child_that_is_stopped_at_its_limit(tmp_path, monkeypatch):
    import subprocess
    stl = tmp_path / "cube.stl"
    cube = _cube()
    assert GF.closed_surface(cube)
    GF._write_stl(stl, cube)
    assert GF.splits_in_time(stl, 120.0)

    def slow(*a, **kw):
        raise subprocess.TimeoutExpired(a[0], kw.get("timeout"))
    monkeypatch.setattr(subprocess, "run", slow)
    assert GF.splits_in_time(stl, 0.01) is False
