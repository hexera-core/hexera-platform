# Responsibility: Verify SHMESH-11k - the surface SHMESH-11 hands the mesher after re-making faces (offsets as
# B-splines) is never less joined than the sewn surface it replaces: faces re-made one for one are sewn back, so two
# offset mid-faces that shared an edge still share it (the air spring's 91 mid-faces came back with no edge shared and
# were meshed in 79 pieces).
# Boundaries: OCP faces built here; split_closed in this process on a written brep.
from __future__ import annotations

import math
from pathlib import Path

import pytest

pytest.importorskip("OCP.BRepPrimAPI")

from OCP import BRepBuilderAPI as BB  # noqa: E402
from OCP.BRep import BRep_Builder  # noqa: E402
from OCP.BRepTools import BRepTools  # noqa: E402
from OCP.Geom import Geom_OffsetSurface  # noqa: E402
from OCP.GeomAPI import GeomAPI_PointsToBSplineSurface  # noqa: E402
from OCP.gp import gp_Pnt  # noqa: E402
from OCP.TColgp import TColgp_Array2OfPnt  # noqa: E402
from OCP.TopoDS import TopoDS_Shape  # noqa: E402

from meshpipeline.cad import midsurface as ms  # noqa: E402
from meshpipeline.engines.gmsh import shell_adapter as SA  # noqa: E402


def _skin(n: int = 6):
    pts = TColgp_Array2OfPnt(1, n, 1, n)
    for i in range(1, n + 1):
        for j in range(1, n + 1):
            x, y = 100.0 * (i - 1) / (n - 1), 100.0 * (j - 1) / (n - 1)
            pts.SetValue(i, j, gp_Pnt(x, y, 2.0 * math.sin(x / 15.0) * math.cos(y / 20.0)))
    return GeomAPI_PointsToBSplineSurface(pts).Surface()


def _sewn_pair(tmp: Path) -> Path:
    """Two offset faces of one skin, side by side (u 0..0.5 and 0.5..1), sewn: one edge shared. As made mid-faces do,
    the two lie a hair apart (offset 1.0 and 1.00002 mm): within the sewing's tolerance, not the exact fuse's."""
    skin = _skin()
    a = BB.BRepBuilderAPI_MakeFace(Geom_OffsetSurface(skin, 1.0), 0.0, 0.5, 0.0, 1.0, 1e-6).Face()
    b = BB.BRepBuilderAPI_MakeFace(Geom_OffsetSurface(skin, 1.00002), 0.5, 1.0, 0.0, 1.0, 1e-6).Face()
    sewing = BB.BRepBuilderAPI_Sewing(1e-3)
    sewing.Add(a)
    sewing.Add(b)
    sewing.Perform()
    p = tmp / "pair.brep"
    BRepTools.Write_s(sewing.SewedShape(), str(p))
    return p


def _shared(path: Path) -> int:
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

    s = TopoDS_Shape()
    BRepTools.Read_s(s, str(path), BRep_Builder())
    m = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(s, TopAbs_EDGE, TopAbs_FACE, m)
    return sum(1 for i in range(1, m.Extent() + 1) if m.FindFromIndex(i).Extent() == 2)


@pytest.fixture
def here(monkeypatch):
    from meshpipeline.cad import two_skins as TS

    monkeypatch.setattr(TS, "_CHILD", [True])     # (the split in this process, not its forked child)
    monkeypatch.setattr(SA, "OFFSET_OPEN_POLES", 10 ** 6)


def test_offset_faces_remade_as_splines_still_share_their_edge(tmp_path, here):
    src = _sewn_pair(tmp_path)
    assert _shared(src) == 1
    out = tmp_path / "out.brep"
    owners = SA.split_closed(src, ["Mid_1", "Mid_2"], out)
    assert sorted(owners) == ["Mid_1", "Mid_2"]
    assert _shared(out) == 1
    s = TopoDS_Shape()
    BRepTools.Read_s(s, str(out), BRep_Builder())
    assert len(ms._faces(s)) == 2


def test_a_rebuild_never_hands_back_more_free_edge_than_the_sewn_surface(tmp_path, here, monkeypatch):
    src = _sewn_pair(tmp_path)
    s0 = TopoDS_Shape()
    BRepTools.Read_s(s0, str(src), BRep_Builder())
    out = tmp_path / "out.brep"
    # (the one-for-one sewing skipped: the general fuse's own result is checked, and sewn again)
    monkeypatch.setattr(SA, "_rebuild_local", lambda *a, **k: None)
    real = SA._sew_back
    calls = []

    def second_only(shape, pieces, out_):
        calls.append(1)
        return None if len(calls) == 1 else real(shape, pieces, out_)

    monkeypatch.setattr(SA, "_sew_back", second_only)
    SA.split_closed(src, ["Mid_1", "Mid_2"], out)
    s = TopoDS_Shape()
    BRepTools.Read_s(s, str(out), BRep_Builder())
    assert SA._free_length(s) <= SA._free_length(s0) * (1 + 1e-6) + 1e-9
    assert _shared(out) == 1
