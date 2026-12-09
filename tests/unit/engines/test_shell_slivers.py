"""SHMESH-151: a sliver tangent to the face beside it taken into that face before a shell is meshed - on B-spline
faces too (on a curved flank SHMESH-150, one surface, merges none of them)."""
from __future__ import annotations

import math
import time

import pytest

gmsh = pytest.importorskip("gmsh")
pytest.importorskip("OCP")

from meshpipeline.engines.gmsh import shell_join as SJ  # noqa: E402


def _bspline_model(path, build) -> int:
    """`build` drawn in gmsh, every face made its own B-spline (as many customer files come), sewn, written."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepBuilderAPI import BRepBuilderAPI_NurbsConvert, BRepBuilderAPI_Sewing
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS_Shape

    raw = path.with_suffix(".raw.brep")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        build(gmsh.model.occ)
        gmsh.model.occ.synchronize()
        gmsh.write(str(raw))
    finally:
        gmsh.finalize()
    s = TopoDS_Shape()
    BRepTools.Read_s(s, str(raw), BRep_Builder())
    sw = BRepBuilderAPI_Sewing(1e-4)
    ex = TopExp_Explorer(s, TopAbs_FACE)
    n = 0
    while ex.More():
        sw.Add(BRepBuilderAPI_NurbsConvert(ex.Current(), True).Shape())
        ex.Next()
        n += 1
    sw.Perform()
    BRepTools.Write_s(sw.SewedShape(), str(path))
    return n


def test_a_bspline_sliver_between_two_plates_is_taken_in(tmp_path):
    def build(occ):
        a = occ.addRectangle(0, 0, 0, 50, 40)
        b = occ.addRectangle(50, 0, 0, 1, 40)        # a 1 mm sliver
        c = occ.addRectangle(51, 0, 0, 30, 40)
        occ.fragment([(2, a)], [(2, b), (2, c)])

    assert _bspline_model(tmp_path / "in.brep", build) == 3
    own0 = ["big", "sliver", "mid"]
    own, rec = SJ.absorb_slivers(tmp_path / "in.brep", own0, tmp_path / "out.brep", size_mm=5.0,
                                 walls=dict.fromkeys(own0, 2.0))
    assert rec.get("faces") == [3, 2] and list(rec["absorbed"]) == ["sliver"], rec
    assert sorted(own) == ["big", "mid"]
    assert rec["absorbed"]["sliver"]["into"] in ("big", "mid")


def test_a_narrow_fillet_is_not_a_sliver(tmp_path):
    def build(occ):
        occ.addRectangle(0, 0, 0, 50, 40)
        cyl = occ.addCylinder(50, 0, -1, 0, 40, 0, 1, angle=math.pi / 2)   # a 1 mm round off the plate's edge
        occ.synchronize()
        keep = [s for _d, s in gmsh.model.getBoundary([(3, cyl)], oriented=False)
                if gmsh.model.getType(2, s) == "Cylinder"]
        occ.remove([(3, cyl)])
        occ.remove([(2, s) for _d, s in occ.getEntities(2) if s not in keep and s != 1], recursive=True)
        occ.fragment([(2, 1)], [(2, s) for s in keep])

    _bspline_model(tmp_path / "in.brep", build)
    own, rec = SJ.absorb_slivers(tmp_path / "in.brep", ["plate", "round"], tmp_path / "out.brep", size_mm=5.0,
                                 walls={"plate": 2.0, "round": 2.0})
    assert own is None and not rec["absorbed"] and rec["why"].get("it turns (a fillet or bend)") == 1, rec


def test_a_sliver_of_another_wall_stays(tmp_path):
    def build(occ):
        a = occ.addRectangle(0, 0, 0, 50, 40)
        b = occ.addRectangle(50, 0, 0, 1, 40)
        occ.fragment([(2, a)], [(2, b)])

    _bspline_model(tmp_path / "in.brep", build)
    own, rec = SJ.absorb_slivers(tmp_path / "in.brep", ["big", "sliver"], tmp_path / "out.brep", size_mm=5.0,
                                 walls={"big": 2.0, "sliver": 3.0})
    assert own is None and rec["why"].get("another wall") == 1


def _spin(seconds: float) -> None:
    """Busy for `seconds` of CPU (a model step that never returns spins: an OCC loop, not a sleep - SURF-21b counts
    a bound in the child's CPU seconds)."""
    t0 = time.process_time()
    while time.process_time() - t0 < seconds:
        pass


def test_a_model_step_that_never_returns_is_stopped():
    t0 = time.time()
    with pytest.raises(TimeoutError):
        SJ.bounded(_spin, 600.0, limit=1.0)
    assert time.time() - t0 < 20.0
    assert SJ.bounded(sum, [1, 2, 3], limit=30.0) == 6


def test_a_bounded_step_runs_inside_a_daemonic_process_too():
    """The shell mesh runs in a daemonic process: a multiprocessing child there is refused, and every bounded step
    (the face merge, the sliver absorb, the joins) failed at once."""
    import multiprocessing as mp

    ctx = mp.get_context("fork")
    recv, send = ctx.Pipe(duplex=False)

    def run() -> None:
        try:
            send.send(SJ.bounded(sum, [1, 2, 3], limit=30.0))
        except BaseException as exc:  # noqa: BLE001 - told to the test
            send.send(f"{type(exc).__name__}: {exc}")

    p = ctx.Process(target=run, daemon=True)
    p.start()
    assert recv.poll(60.0)
    got = recv.recv()
    p.join(10.0)
    assert got == 6
