"""IGES-SAFE-1 (cad/iges_read): an IGES file is first read in a child process, so a file that crashes or hangs
OpenCascade's reader is unreadable - said in plain words with the way on (STEP) - instead of taking down the process
that reads it. Live grid, 18 Dec: the missile IGES (written by gmsh's OpenCascade 7.8) crashed the geometry check's
worker twice; the check "did not finish" and no run could start."""
from __future__ import annotations

import subprocess

import pytest

pytest.importorskip("OCP")


@pytest.fixture()
def fresh(tmp_path, monkeypatch):
    """The trial verdicts start empty and are kept in this test's own folder."""
    from meshpipeline.cad import iges_read
    monkeypatch.setattr(iges_read, "_verdicts", {})
    monkeypatch.setattr(iges_read, "_failed", {})
    monkeypatch.setattr(iges_read, "_cache_dir", lambda: tmp_path / "trial_cache")
    return iges_read


def _box_iges(path):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.IGESControl import IGESControl_Writer

    w = IGESControl_Writer("MM", 1)
    w.AddShape(BRepPrimAPI_MakeBox(10.0, 20.0, 30.0).Shape())
    w.ComputeModel()
    assert w.Write(str(path))
    return path


def _faces(shape) -> int:
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    n, ex = 0, TopExp_Explorer(shape, TopAbs_FACE)
    while ex.More():
        n += 1
        ex.Next()
    return n


def _child_ends(monkeypatch, iges_read, returncode=None, raises=None):
    calls = []

    def _run(args, **kw):
        calls.append(args)
        if raises is not None:
            raise raises
        return subprocess.CompletedProcess(args, returncode, stdout="", stderr="")
    monkeypatch.setattr(iges_read.subprocess, "run", _run)
    return calls


def test_a_file_that_crashes_the_reader_is_unreadable_and_says_upload_step(tmp_path, monkeypatch, fresh):
    from OCP.IFSelect import IFSelect_RetDone

    from meshpipeline.cad.scout import UnreadableCad, read_cad
    path = _box_iges(tmp_path / "part.igs")
    _child_ends(monkeypatch, fresh, returncode=-11)          # SIGSEGV in the child
    assert fresh.iges_reader().ReadFile(str(path)) != IFSelect_RetDone
    words = fresh.read_failure(str(path))
    assert "crash" in words and "STEP" in words
    with pytest.raises(fresh.IgesReadError, match="crash"):
        fresh.read_iges(path)
    with pytest.raises(UnreadableCad, match="STEP"):        # the geometry check's reading says it, not a dead worker
        read_cad(path)
    with pytest.raises(fresh.IgesReadError):                 # never handed to gmsh, whose import hangs on such a file
        with fresh.gmsh_import_path(path):
            pass


def test_a_file_that_hangs_the_reader_is_said_too(tmp_path, monkeypatch, fresh):
    path = _box_iges(tmp_path / "part.igs")
    _child_ends(monkeypatch, fresh, raises=subprocess.TimeoutExpired("python", fresh.TRIAL_LIMIT_S))
    assert "without finishing" in fresh.trial_read(path)


def test_the_verdict_is_kept_per_file_content(tmp_path, monkeypatch, fresh):
    path = _box_iges(tmp_path / "part.igs")
    calls = _child_ends(monkeypatch, fresh, returncode=-11)
    first = fresh.trial_read(path)
    assert fresh.trial_read(path) == first and len(calls) == 1
    monkeypatch.setattr(fresh, "_verdicts", {})               # another process on this machine: read from disk
    assert fresh.trial_read(path) == first and len(calls) == 1


def test_no_child_leaves_the_read_as_it_was(tmp_path, monkeypatch, fresh):
    path = _box_iges(tmp_path / "part.igs")
    _child_ends(monkeypatch, fresh, raises=OSError("no python"))
    assert fresh.trial_read(path) == ""
    assert _faces(fresh.read_iges(path)) == 6


def test_a_file_the_child_reads_is_read_here_as_before(tmp_path, fresh):
    path = _box_iges(tmp_path / "part.igs")
    assert fresh.trial_read(path) == ""                       # the real child
    assert _faces(fresh.read_iges(path)) == 6


def test_the_grid_missile_written_by_gmsh_does_not_take_the_reader_down(tmp_path, fresh):
    """The live grid's missile, made and written exactly as the grid made it. The OpenCascade here crashes on it in
    TransferRoots; read through the product's reader it is unreadable, in words, and this process lives on."""
    gmsh = pytest.importorskip("gmsh")
    import math
    path = tmp_path / "ext_missile.igs"
    gmsh.initialize(["-noenv"])
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        body, _ = occ.fuse([(3, occ.addCylinder(0, 0, 0, 400, 0, 0, 25))], [(3, occ.addCone(400, 0, 0, 120, 0, 0, 25, 0))])
        fins = []
        for ang in (0, 90, 180, 270):
            f = occ.addBox(20, -2, 25, 70, 4, 45)
            occ.rotate([(3, f)], 0, 0, 0, 1, 0, 0, math.radians(ang))
            fins.append((3, f))
        occ.fuse(body, fins)
        occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    words = fresh.trial_read(path)
    if not words:
        pytest.skip("this OpenCascade reads the gmsh-written missile now")
    assert "crash" in words or "without finishing" in words
    from meshpipeline.cad.scout import UnreadableCad, read_cad
    with pytest.raises(UnreadableCad, match="STEP"):
        read_cad(path)
