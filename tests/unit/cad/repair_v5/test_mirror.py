"""CRS v5 lane G: the mirror break (`repair_v5.mirror`, `mirror_kernel`, `local_facets.SplitMirror`).

The shaft-in-bore part (e63710eae340 + six ABC copies) failed gmsh_alt only on FLAT tets between mirror-image faces of
one body (a serration tooth's two flanks, a sheave's two webs/fillets); split_mirror cuts one face of each pair."""

from __future__ import annotations

import math

import pytest


@pytest.fixture(autouse=True)
def _kernel_modules():
    # the kernel modules import one another through `kernel_calls`; importing one of them first is a cycle
    import meshpipeline.cad.repair_v4.kernel_calls  # noqa: F401


def _lq_defect(**cause):
    from meshpipeline.cad.repair_v4.local_verify import Defect

    base = {"kind": "sliver", "aim": ["F417", "F418"], "fault": {"e_mm": 2.186}}
    return Defect("S@F298@alone:B7", "mesher", "low_quality", ("F298",), member="gmsh_alt", cls="low_quality",
                  cause={**base, **cause}, rule="r",
                  measurement={"alone": {"what": "body", "bodies": ["B7"], "h_mm": 21.86}})


def test_mirror_pairs_are_wanted_once_for_a_low_quality_mesher_defect():
    import dataclasses

    from meshpipeline.cad.repair_v5 import mirror as MR

    assert MR.wants_mirror(_lq_defect())
    assert not MR.wants_mirror(_lq_defect(mirror_faces=[]))
    assert not MR.wants_mirror(dataclasses.replace(_lq_defect(), cls="brep_invalid"))


def test_aim_mirror_puts_split_mirror_first_when_the_failure_sits_on_a_pair():
    from meshpipeline.cad.repair_v4.seq import aim_reason, params_for
    from meshpipeline.cad.repair_v5 import mirror as MR
    from meshpipeline.cad.repair_v5 import quality as QL

    pairs = [["F417", "F430", 1.31], ["F500", "F501", 4.76]]
    aimed = MR.aim_mirror(_lq_defect(), pairs, {"F417", "F418"})
    assert aimed.cause["mirror_faces"] == ["F417", "F500"] and aimed.cause["mirror_located"]
    menu = MR.mirror_menu(aimed, QL.SLIVER_LADDER)
    assert menu[0] == ("split_mirror",) and menu[1:] == tuple(QL.SLIVER_LADDER)
    assert MR.mirror_menu(aimed, menu) == menu                       # never twice
    assert aim_reason("split_mirror", aimed) is None
    targets, params = params_for("split_mirror", aimed)
    assert targets == ["F417", "F500"] and params == {"at": MR.AT}
    # only the live ones
    assert params_for("split_mirror", aimed, live={"F500"})[0] == ["F500"]


def test_a_pair_off_the_located_faces_goes_last_and_no_pair_changes_nothing():
    from meshpipeline.cad.repair_v4.seq import NoParameters, params_for
    from meshpipeline.cad.repair_v5 import mirror as MR
    from meshpipeline.cad.repair_v5 import quality as QL

    aimed = MR.aim_mirror(_lq_defect(), [["F600", "F601", 7.9]], {"F417"})
    assert not aimed.cause["mirror_located"]
    assert MR.mirror_menu(aimed, QL.SLIVER_LADDER)[-1] == ("split_mirror",)
    plain = _lq_defect()
    assert MR.mirror_menu(plain, QL.SLIVER_LADDER) == tuple(QL.SLIVER_LADDER)
    with pytest.raises(NoParameters):
        params_for("split_mirror", plain)


def test_reflect_and_mirror_plane_are_exact():
    from meshpipeline.cad.repair_v5.mirror_kernel import mirror_plane, reflect

    origin, normal, d = mirror_plane({"centroid": (0.0, -1.0, 2.0)}, {"centroid": (0.0, 3.0, 2.0)})
    assert d == 4.0 and origin == (0.0, 1.0, 2.0) and normal == (0.0, 1.0, 0.0)
    assert reflect((5.0, -0.5, 7.0), origin, normal) == (5.0, 2.5, 7.0)
    assert mirror_plane({"centroid": (1, 1, 1)}, {"centroid": (1, 1, 1)}) is None
    q = reflect((1.0, 2.0, 3.0), (0.0, 0.0, 0.0), (1 / math.sqrt(2), 1 / math.sqrt(2), 0.0))
    assert q == pytest.approx((-2.0, -1.0, 3.0))


def _plate_with_tooth(path):
    """A 40 x 40 x 4 plate with a 1.3 mm thick, 6 mm tall, 30 mm long rib on top: the rib's two side faces are a
    mirror pair (1.3 mm apart, material between); the plate's top and bottom are not (different areas)."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Pnt

    plate = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 40, 40, 4).Shape()
    rib = BRepPrimAPI_MakeBox(gp_Pnt(5, 19.35, 4), 30, 1.3, 6).Shape()
    fused = BRepAlgoAPI_Fuse(plate, rib)
    fused.Build()
    BRepTools.Write_s(fused.Shape(), str(path))


def test_the_kernel_finds_the_rib_flanks_and_the_op_cuts_one(tmp_path):
    pytest.importorskip("OCP")
    from meshpipeline.cad.repair_v4 import ws_kernel
    from meshpipeline.cad.repair_v4.ops.local_facets import _split_mirror
    from meshpipeline.cad.repair_v5.mirror_kernel import v5_mirror_pairs

    brep = tmp_path / "rib.brep"
    _plate_with_tooth(brep)
    got = v5_mirror_pairs({"brep_path": str(brep), "faces": [], "max_gap_mm": 2.0, "tol_mm": 1e-4})
    assert len(got["pairs"]) == 1 and not got["truncated"]
    a, b, gap = got["pairs"][0]
    assert gap == pytest.approx(1.3)
    # wider than the gap allows: nothing
    assert v5_mirror_pairs({"brep_path": str(brep), "faces": [], "max_gap_mm": 1.0, "tol_mm": 1e-4})["pairs"] == []

    out = tmp_path / "cut.brep"
    before = ws_kernel._maps(ws_kernel.read_brep(str(brep)))["face"].Extent()
    rec = _split_mirror({"brep_path": str(brep), "faces": [a], "target_ids": [f"F{a}"], "params": {"at": 0.37},
                         "out_path": str(out), "quantum": 1e-6})
    assert "declined" not in rec, rec
    assert rec["params"]["measured"]["old_to_new"] == 0.0
    after = ws_kernel._maps(ws_kernel.read_brep(str(out)))["face"].Extent()
    assert after == before + 1
    # the cut flank no longer mirrors its partner
    assert v5_mirror_pairs({"brep_path": str(out), "faces": [], "max_gap_mm": 2.0, "tol_mm": 1e-4})["pairs"] == []


def test_find_mirror_asks_for_every_body_s_pairs_with_the_located_ones_first():
    from meshpipeline.cad.repair_v4.workspace import Workspace
    from meshpipeline.cad.repair_v5 import mirror as MR

    sent = {}

    class _Result:
        ok = True
        value = {"pairs": [[7, 9, 1.31], [20, 21, 4.76]], "truncated": False}

    class _Pool:
        def call(self, fn, payload, timeout_s=None):
            sent.update(fn=fn, **payload)
            return _Result()

    ids = dict.fromkeys(("F417", "F418", "F298", "F7", "F9", "F20", "F21", "B7"), "fp")
    indices = {"F417": 1, "F418": 2, "F298": 3, "F7": 7, "F9": 9, "F20": 20, "F21": 21, "B7": 7}
    ws = Workspace("x.brep", ids, {}, [], "x.brep", indices=indices)
    got = MR.find_mirror(_Pool(), ws, _lq_defect())
    assert sent["fn"] == "v5_mirror_pairs" and sent["scope"] == "part"
    assert sent["max_gap_mm"] == pytest.approx(MR.GAP_OF_H * 21.86) and sent["max_pairs"] == MR.MAX_PAIRS
    assert got is not None and got.cause["mirror_faces"] == ["F7", "F20"]


def test_the_kernel_scope_part_reaches_every_solid(tmp_path):
    pytest.importorskip("OCP")
    from OCP.BRep import BRep_Builder
    from OCP.BRepTools import BRepTools
    from OCP.TopoDS import TopoDS_Compound

    from meshpipeline.cad.repair_v5.mirror_kernel import v5_mirror_pairs

    one, two = tmp_path / "a.brep", tmp_path / "b.brep"
    _plate_with_tooth(one)
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Trsf, gp_Vec

    from meshpipeline.cad.repair_v4 import ws_kernel

    shape = ws_kernel.read_brep(str(one))

    move = gp_Trsf()
    move.SetTranslation(gp_Vec(100, 0, 0))
    builder, comp = BRep_Builder(), TopoDS_Compound()
    builder.MakeCompound(comp)
    builder.Add(comp, shape)
    builder.Add(comp, BRepBuilderAPI_Transform(shape, move, True).Shape())
    BRepTools.Write_s(comp, str(two))
    base = {"brep_path": str(two), "max_gap_mm": 2.0, "tol_mm": 1e-4}
    assert len(v5_mirror_pairs({**base, "faces": [1]})["pairs"]) == 1          # the seed's solid only
    assert len(v5_mirror_pairs({**base, "faces": [1], "scope": "part"})["pairs"]) == 2


def test_the_op_staggers_the_partner_cut(tmp_path):
    pytest.importorskip("OCP")
    from meshpipeline.cad.repair_v4 import ws_kernel
    from meshpipeline.cad.repair_v4.ops.local_facets import _split_mirror
    from meshpipeline.cad.repair_v5.mirror_kernel import v5_mirror_pairs

    brep = tmp_path / "rib.brep"
    _plate_with_tooth(brep)
    a, b, _gap = v5_mirror_pairs({"brep_path": str(brep), "faces": [], "max_gap_mm": 2.0, "tol_mm": 1e-4})["pairs"][0]
    out = tmp_path / "cut.brep"
    before = ws_kernel._maps(ws_kernel.read_brep(str(brep)))["face"].Extent()
    rec = _split_mirror({"brep_path": str(brep), "faces": [a, b], "target_ids": [f"F{a}", f"F{b}"],
                         "params": {"at": 0.37, "at_partner": 0.2, "firsts": 1}, "out_path": str(out),
                         "quantum": 1e-6})
    assert "declined" not in rec, rec
    assert rec["params"]["measured"]["dropped_unstable"] == []
    assert ws_kernel._maps(ws_kernel.read_brep(str(out)))["face"].Extent() == before + 2
    # both faces cut, at different places: still no mirror pair
    assert v5_mirror_pairs({"brep_path": str(out), "faces": [], "max_gap_mm": 2.0, "tol_mm": 1e-4})["pairs"] == []
