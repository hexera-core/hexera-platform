# Responsibility: Verify the CFD package (cad/simplify/cfd_package): every feature a flow mesh may lose removed together and written as a new STEP, fastener seats kept, the FEA check's own rules (the volume cap, the inside corner) not applied, and a part with nothing to remove refused.
# Boundaries: real OpenCASCADE geometry on small plates; nothing is meshed or solved.
from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("OCP")

import meshpipeline.settings.cad_simplify as scfg  # noqa: E402
from meshpipeline.cad.simplify import cfd_package as P  # noqa: E402
from meshpipeline.cad.simplify.contracts import FeatureKind  # noqa: E402


@pytest.fixture(autouse=True)
def _enabled(monkeypatch):
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", True)


def _plate(path: Path, holes, *, counterbore=None) -> Path:
    """A 200 x 60 x 10 plate with through holes (x, r), and optionally a counterbore (x, r_bore, r_head, depth)."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    def cyl(x, r, z0, h):
        return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, 30, z0), gp_Dir(0, 0, 1)), r, h).Shape()
    s = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(200, 60, 10)).Shape()
    for x, r in holes:
        s = BRepAlgoAPI_Cut(s, cyl(x, r, -1, 12)).Shape()
    if counterbore:
        x, r, R, d = counterbore
        s = BRepAlgoAPI_Cut(BRepAlgoAPI_Cut(s, cyl(x, r, -1, 12)).Shape(), cyl(x, R, 10 - d, d + 1)).Shape()
    w = STEPControl_Writer()
    Interface_Static.SetCVal_s("write.step.unit", "MM")
    w.Transfer(s, STEPControl_AsIs)
    w.Write(str(path))
    return path


def _holes(path: Path) -> int:
    from meshpipeline.cad.repair.brep import _read_shape
    from meshpipeline.cad.simplify.recognise import recognise
    return sum(1 for c in recognise(_read_shape(path))[0] if c.kind is FeatureKind.hole)


def test_every_feature_a_flow_mesh_may_lose_comes_off_together_as_a_new_step(tmp_path):
    src = _plate(tmp_path / "part.step", [(60, 4.0), (140, 2.0)])
    pkg = P.build_package(src, tmp_path / "package.step")
    assert sorted(pkg.removed) and len(pkg.removed) == 2 and pkg.failed == {}
    assert _holes(tmp_path / "package.step") == 0 and _holes(src) == 2           # the input is left as it was
    assert pkg.volume_change is not None and pkg.volume_change > 0               # filled holes add material


def test_a_fastener_seat_stays_in_the_package_part(tmp_path):
    # owner, 13 Dec: fastener holes are kept - for the flow mesh as for the stiffness check
    src = _plate(tmp_path / "part.step", [(140, 2.0)], counterbore=(60, 3.0, 5.5, 4.0))
    pkg = P.build_package(src, tmp_path / "package.step")
    assert sorted(set(pkg.kept.values())) == ["fastener_seat"] and len(pkg.kept) == 2   # the bore and its counterbore
    assert len(pkg.removed) == 1 and _holes(tmp_path / "package.step") == 2


def test_the_fea_volume_cap_is_not_the_packages_the_flow_check_decides_it(tmp_path, monkeypatch):
    # three 10 mm holes are 8% of the plate: past the FEA attempt's 5% cap, packaged all the same, the change recorded
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_MAX_VOLUME_CHANGE", 0.05)
    src = _plate(tmp_path / "part.step", [(40, 10.0), (100, 10.0), (160, 10.0)])
    pkg = P.build_package(src, tmp_path / "package.step")
    assert len(pkg.removed) == 3 and pkg.volume_change > 0.05


def test_a_part_with_nothing_a_flow_mesh_may_lose_is_refused_and_says_what_it_kept(tmp_path):
    src = _plate(tmp_path / "part.step", [], counterbore=(60, 3.0, 5.5, 4.0))
    with pytest.raises(P.PackageRefused, match="no candidate") as e:
        P.build_package(src, tmp_path / "package.step")
    assert set(e.value.package.kept.values()) == {"fastener_seat"}
    assert not (tmp_path / "package.step").exists()


def test_the_package_never_overwrites_its_input(tmp_path):
    src = _plate(tmp_path / "part.step", [(60, 4.0)])
    with pytest.raises(ValueError, match="never overwrites"):
        P.build_package(src, src)


def test_the_inside_corner_rule_is_the_stress_checks_not_the_flow_meshs(monkeypatch):
    # a sharp inside corner is a stress singularity, nothing to a flow mesh: corners=False never asks
    import meshpipeline.cad.simplify.simplify as S
    asked: list = []
    monkeypatch.setattr(S, "corner_making", lambda *a: asked.append(1) or ["a"])
    _, kept = S._without_new_corners("shape", "simplified", ["a"], {"a": object()}, {"a": ()}, 1e-4, {},
                                     corners=False)
    assert kept == ["a"] and asked == []


def test_a_capped_removal_call_is_a_feature_the_kernel_could_not_remove_never_a_late_one(monkeypatch):
    # the CFD package fails fast call by call (pedal_driven_pump: 0.19 mm rounds took 52-64 s each to fail), with more
    # time for a call that removes more faces
    import meshpipeline.cad.simplify.simplify as S
    budgets: list = []

    class Kids:
        def call(self, shape, sigs, tol, budget_s):
            budgets.append(budget_s)
            return None, "", True                                   # the child was stopped at its budget
    monkeypatch.setattr(S, "_KERNEL", __import__("contextvars").ContextVar("k", default=Kids()))
    token = S.CALL_CAP.set(3.0)
    try:
        out, why = S._defeature_one("shape", ["f1", "f2", "f3", "f4"], [], 1e-4, deadline=10 ** 12)
    finally:
        S.CALL_CAP.reset(token)
    assert out is None and why == "the kernel did not finish removing it within 4 s" and budgets == [4.0]
    # with no cap (the FEA attempt), the removal's clock alone bounds the call, and a stop is late
    budgets.clear()
    out, why = S._defeature_one("shape", ["f1"], [], 1e-4, deadline=__import__("time").monotonic() + 1.0)
    assert why == S.REMOVE_LATE_WHY and budgets[0] > S.REMOVE_GRACE_S


def _rounded_plate(path: Path) -> Path:
    """A 200 x 60 x 10 plate, its four outline corners rounded (r 6), with two through holes."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    box = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(200, 60, 10)).Shape()
    fillet = BRepFilletAPI_MakeFillet(box)
    ex = TopExp_Explorer(box, TopAbs_EDGE)
    while ex.More():
        e = TopoDS.Edge_s(ex.Current())
        c = BRepAdaptor_Curve(e)
        p0, p1 = c.Value(c.FirstParameter()), c.Value(c.LastParameter())
        if abs(p0.X() - p1.X()) < 1e-9 and abs(p0.Y() - p1.Y()) < 1e-9:      # a vertical edge: an outline corner
            fillet.Add(6.0, e)
        ex.Next()
    s = fillet.Shape()
    for x in (60.0, 140.0):
        s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, 30, -1), gp_Dir(0, 0, 1)), 4.0, 12).Shape()).Shape()
    w = STEPControl_Writer()
    Interface_Static.SetCVal_s("write.step.unit", "MM")
    w.Transfer(s, STEPControl_AsIs)
    w.Write(str(path))
    return path


def test_a_package_of_holes_alone_keeps_the_rounds_that_shape_the_flow(tmp_path):
    # holeplate_r4 (15 Dec): its outline rounds sharpened moved drag 0.79%, its holes filled 0.04%
    src = _rounded_plate(tmp_path / "rounded.step")
    whole = P.build_package(src, tmp_path / "whole.step")
    assert set(whole.removed_kinds.values()) == {"hole", "blend"}
    holes = P.build_package(src, tmp_path / "holes.step", kinds={FeatureKind.hole})
    assert set(holes.removed_kinds.values()) == {"hole"} and len(holes.removed) == 2
    assert set(holes.kept.values()) == {"out_of_scope"}
    assert all(k in P.KEPT for k in holes.kept.values())
    assert P.SHAPING == {FeatureKind.blend, FeatureKind.chamfer}
