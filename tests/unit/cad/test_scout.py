# Responsibility: Verify the geometry scout reads what a part is from its CAD alone - a pipe wall,
# the fluid inside a pipe, a body in a flow - and proposes its openings, sizes, a point inside the
# flow and first-guess roles, with every number in metres and every sticker numbered from 1.
# Boundaries: real OpenCASCADE solids written to STEP; no model, no rendering.
from __future__ import annotations

import math

import pytest

try:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
except Exception:  # noqa: BLE001
    pytest.skip("OCP not available", allow_module_level=True)

from pathlib import Path

from meshpipeline.cad.scout import UnreadableCad, scout_cad, write_view_stl
from meshpipeline.cad.unit_evidence import parser_applied_unit
from meshpipeline.contracts.coordinate_state import from_occ_transfer
from meshpipeline.contracts.geometry_units import (
    GeometryInterpretation,
    LengthUnit,
    ResolutionBasis,
)


def _prepared(path: Path):
    interp = GeometryInterpretation(
        interpretation_id="t", owner_id="t", geometry_source_id="t",
        unit=LengthUnit.millimetre, scale_to_metres=1e-3,
        basis=ResolutionBasis.file_declared, evidence="test")
    return from_occ_transfer(interp, parser_applied_unit(path))


def _write(shape, path: Path) -> Path:
    w = STEPControl_Writer()
    assert Interface_Static.SetCVal_s("write.step.unit", "MM")
    w.Transfer(shape, STEPControl_AsIs)
    w.Write(str(path))
    return path


def _cyl(radius: float, length: float, origin=(0, 0, 0), axis=(1, 0, 0)):
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*origin), gp_Dir(*axis)), radius, length).Shape()


def _tube(path: Path, r_out=50.0, r_in=40.0, length=300.0) -> Path:
    """A pipe wall: a cylinder with its bore cut out. Its two ends are RINGS."""
    return _write(BRepAlgoAPI_Cut(_cyl(r_out, length), _cyl(r_in, length)).Shape(), path)


def _fluid(path: Path, r=40.0, length=300.0) -> Path:
    """The fluid inside that pipe: a plain cylinder. Its two ends are DISCS."""
    return _write(_cyl(r, length), path)


def _tee(path: Path) -> Path:
    """A tee's wall: a main run along x and a branch up z, one bore through both."""
    outer = BRepAlgoAPI_Fuse(_cyl(50.0, 300.0), _cyl(30.0, 150.0, (150, 0, 0), (0, 0, 1))).Shape()
    bore = BRepAlgoAPI_Fuse(_cyl(40.0, 300.0), _cyl(22.0, 150.0, (150, 0, 0), (0, 0, 1))).Shape()
    return _write(BRepAlgoAPI_Cut(outer, bore).Shape(), path)


def _scout(path: Path):
    return scout_cad(path, prepared=_prepared(path))


def test_a_pipe_wall_is_read_as_a_wall_with_two_ring_openings(tmp_path):
    r = _scout(_tube(tmp_path / "tube.step"))
    assert (r.body_kind, r.input_kind, r.flow) == ("pipe_wall", "body-surface", "internal")
    assert [o.kind for o in r.openings] == ["ring", "ring"]
    assert [o.role for o in r.openings] == ["inlet", "outlet"]
    # the opening is the BORE, not the ring of metal: 80 mm across, in metres
    for o in r.openings:
        assert o.equivalent_diameter == pytest.approx(0.080, rel=0.01)
        assert o.shape == "circle"
        assert o.clear_ahead and o.on_extremity
    # the inlet is the lower end along the pipe's axis, and both normals point out of the part
    assert r.openings[0].centroid[0] == pytest.approx(0.0, abs=1e-6)
    assert r.openings[0].normal[0] < 0 and r.openings[1].normal[0] > 0
    assert r.size == pytest.approx((0.300, 0.100, 0.100), rel=0.01)


def test_the_fluid_inside_the_pipe_is_read_as_a_fluid_body_with_disc_openings(tmp_path):
    r = _scout(_fluid(tmp_path / "fluid.step"))
    assert (r.body_kind, r.input_kind, r.flow) == ("single_solid", "fluid-domain", "internal")
    assert [o.kind for o in r.openings] == ["disc", "disc"]
    assert [o.equivalent_diameter for o in r.openings] == pytest.approx([0.080, 0.080], rel=0.01)


def test_the_point_inside_the_flow_is_in_the_fluid_and_out_of_the_metal(tmp_path):
    wall = _scout(_tube(tmp_path / "tube.step"))
    fluid = _scout(_fluid(tmp_path / "fluid.step"))
    for r in (wall, fluid):
        assert r.seed_point is not None
        x, y, z = r.seed_point
        assert 0.0 < x < 0.300
        assert math.hypot(y, z) < 0.040          # inside the bore, for both readings of the pipe


def test_a_box_is_a_body_in_a_flow_with_no_openings(tmp_path):
    r = _scout(_write(BRepPrimAPI_MakeBox(100.0, 50.0, 30.0).Shape(), tmp_path / "box.step"))
    assert (r.input_kind, r.flow) == ("solid-body", "external")
    # nothing proposed - no point inside a flow is sought - but its flat ends are kept, so a user who
    # says the fluid flows through it after all has openings to confirm
    assert r.seed_point is None and all(o.kind == "disc" for o in r.openings)
    # WORD-tmp8 (S07-16): what it means for the flow, in everyday words
    assert any("a solid part the flow goes around" in n for n in r.notes)


def test_a_tee_has_three_openings_one_of_them_the_feed(tmp_path):
    r = _scout(_tee(tmp_path / "tee.step"))
    assert r.input_kind == "body-surface"
    assert len(r.openings) == 3 and all(o.kind == "ring" for o in r.openings)
    assert [o.role for o in r.openings].count("inlet") == 1
    assert [o.role for o in r.openings].count("outlet") == 2
    # the branch is the small one and never the feed by the area rule
    branch = min(r.openings, key=lambda o: o.area)
    assert branch.role == "outlet" and branch.equivalent_diameter == pytest.approx(0.044, rel=0.02)
    assert branch.normal[2] > 0.99


def test_stickers_are_numbered_from_one_and_the_dict_carries_millimetres(tmp_path):
    d = _scout(_tee(tmp_path / "tee.step")).as_dict()
    assert [o["id"] for o in d["openings"]] == [1, 2, 3]
    assert len({o["name"] for o in d["openings"]}) == 3
    assert all("diameter_mm" in o and "centroid_mm" in o for o in d["openings"])
    assert d["size_mm"] == pytest.approx([300.0, 100.0, 200.0], rel=0.01)   # -50 to +150 in z
    assert 0.0 < d["confidence"]["openings"] <= 1.0


def test_the_view_skin_is_written_in_metres(tmp_path):
    src = _tube(tmp_path / "tube.step")
    stl = write_view_stl(src, tmp_path / "skin.stl", prepared=_prepared(src))
    from meshpipeline.cad.stl_io import read_stl_triangles
    tris = read_stl_triangles(stl)
    assert tris
    xs = [v[0] for t in tris for v in t]
    assert max(xs) == pytest.approx(0.300, rel=0.01)


def test_a_file_that_is_not_cad_is_refused_in_plain_words(tmp_path):
    good = _tube(tmp_path / "tube.step")
    bad = tmp_path / "bad.step"
    bad.write_text("this is not a STEP file")
    with pytest.raises(UnreadableCad, match="could not be read"):
        scout_cad(bad, prepared=_prepared(good))


# ----------------------------------------------------------------------- flange twins ----
def _ring(x, nx, *, on_extremity, side=0.1):
    from meshpipeline.cad.scout import Opening
    return Opening(face_index=int(x * 1000), kind="ring", centroid=(x, 0.0, 0.0), normal=(nx, 0.0, 0.0),
                   area=side * side, wh=(side, side), clear_ahead=True, on_extremity=on_extremity)


def test_a_flange_plates_inner_face_is_the_same_mouth_and_is_dropped():
    from meshpipeline.cad.scout import drop_flange_twins
    outer_a, inner_a = _ring(0.0, -1.0, on_extremity=True), _ring(0.014, 1.0, on_extremity=False)
    inner_b, outer_b = _ring(0.986, -1.0, on_extremity=False), _ring(1.0, 1.0, on_extremity=True)
    kept = drop_flange_twins([inner_a, outer_a, outer_b, inner_b])
    assert [round(o.centroid[0], 3) for o in kept] == [0.0, 1.0]           # the two outer faces


def test_the_two_ends_of_a_short_pipe_are_not_twins():
    from meshpipeline.cad.scout import drop_flange_twins
    a, b = _ring(0.0, -1.0, on_extremity=True), _ring(0.3, 1.0, on_extremity=True)
    assert len(drop_flange_twins([a, b])) == 2                             # a pipe apart, not a plate


def test_without_an_extremity_hint_the_face_pointing_away_from_the_part_wins():
    from meshpipeline.cad.scout import drop_flange_twins
    # the part lies at positive x; the outer face at x=0 points to -x, away from it
    outer, inner = _ring(0.0, -1.0, on_extremity=False), _ring(0.01, 1.0, on_extremity=False)
    kept = drop_flange_twins([inner, outer], centre=(0.5, 0.0, 0.0))
    assert len(kept) == 1 and kept[0].normal == (-1.0, 0.0, 0.0)


def test_a_manifolds_short_run_keeps_both_mouths_however_long_the_branch():
    from meshpipeline.cad.scout import drop_flange_twins
    # a 2 m branch makes the part's diagonal long; the run's two 100 mm mouths sit 40 mm apart,
    # opposite and coaxial - a tenth of the part - but both are at the part's ends, and a plate's
    # inner face never is
    a, b = _ring(0.0, -1.0, on_extremity=True), _ring(0.04, 1.0, on_extremity=True)
    branch = _ring(2.0, 1.0, on_extremity=True)
    assert len(drop_flange_twins([a, b, branch])) == 3


def test_a_small_bores_thick_flange_is_still_one_mouth():
    from meshpipeline.cad.scout import drop_flange_twins
    # a 25 mm bore with a 16 mm plate: thicker than half the bore, thinner than any plate cap
    outer, inner = _ring(0.0, -1.0, on_extremity=True, side=0.022), _ring(0.016, 1.0, on_extremity=False, side=0.024)
    assert len(drop_flange_twins([outer, inner])) == 1


def test_a_short_reducers_unequal_mouths_are_two_openings():
    from meshpipeline.cad.scout import drop_flange_twins
    # 100 mm in, 60 mm out, 30 mm apart: the same axis, close, opposite - and not the same hole
    wide, narrow = _ring(0.0, -1.0, on_extremity=True, side=0.1), _ring(0.03, 1.0, on_extremity=True, side=0.06)
    assert len(drop_flange_twins([wide, narrow])) == 2
    # a plate's inner face is the same hole plus a wall: still one mouth
    outer, inner = _ring(0.0, -1.0, on_extremity=True, side=0.1), _ring(0.01, 1.0, on_extremity=False, side=0.108)
    assert len(drop_flange_twins([outer, inner])) == 1


def test_every_measured_flat_face_rides_along_for_the_stage():
    from meshpipeline.cad.scout import Opening, measured_faces
    a = Opening(face_index=3, kind="ring", centroid=(0.0, 0.0, 0.0), normal=(-1.0, 0.0, 0.0), area=0.01,
                wh=(0.1128, 0.1128), clear_ahead=True, on_extremity=True)
    b = Opening(face_index=7, kind="disc", centroid=(1.0, 0.0, 0.0), normal=(1.0, 0.0, 0.0), area=0.02,
                wh=(0.2, 0.1), clear_ahead=False, on_extremity=False)
    faces = measured_faces([a, b])
    assert [f["face"] for f in faces] == [7, 3]                    # largest first
    assert faces[1]["shape"] == "circle" and faces[1]["diameter_mm"] == 112.84
    assert faces[0]["shape"] == "rectangle" and faces[0]["width_mm"] == 200.0 and faces[0]["height_mm"] == 100.0
    assert faces[1]["centroid_mm"] == [0.0, 0.0, 0.0] and faces[0]["normal"] == [1.0, 0.0, 0.0]


# ---------------------------------------------------------------------- stacked rings ----
def _band(x, side, *, y=0.0, nx=-1.0, kind="ring", outer=None):
    from meshpipeline.cad.scout import Opening
    return Opening(face_index=int(x * 1e5 + side * 1e3), kind=kind, centroid=(x, y, 0.0), normal=(nx, 0.0, 0.0),
                   area=side * side, wh=(side, side), clear_ahead=True, on_extremity=True,
                   outer_wh=(outer, outer) if outer is not None else (0.0, 0.0))


def test_a_flanged_end_drawn_as_concentric_bands_is_one_mouth_the_smallest_hole():
    from meshpipeline.cad.scout import drop_stacked_rings
    # duct_radius_elbow's end: gasket face, duct wall, a 2 mm step, a chamfer - four rings over
    # one spot, all facing -x, holes 650 / 600 / 600 / 596 mm, each band's outer edge the hole
    # of the band around it
    bands = [_band(0.0, 0.65, outer=0.8), _band(0.0, 0.60, outer=0.65), _band(0.002, 0.60, outer=0.61),
             _band(0.0, 0.596, outer=0.60)]
    kept = drop_stacked_rings(bands)
    assert len(kept) == 1 and kept[0].wh == (0.596, 0.596)
    # the same bands in any order
    kept = drop_stacked_rings([bands[3], bands[0], bands[2], bands[1]])
    assert len(kept) == 1 and kept[0].wh == (0.596, 0.596)


def test_a_coaxial_fittings_two_ports_face_the_same_way_in_one_plane_and_both_stay():
    from meshpipeline.cad.scout import drop_stacked_rings
    # an inner tube (bore 50, outside 56) inside an outer tube (bore 100): the annular passage
    # between 56 and 100 is the second port, so the inner ring does not fill the outer's hole
    inner, outer = _band(0.0, 0.05, outer=0.056), _band(0.0, 0.10, outer=0.11)
    assert len(drop_stacked_rings([inner, outer])) == 2
    assert len(drop_stacked_rings([outer, inner])) == 2
    # the bores nearly the same (90 and 100) with a 4 mm annular passage: still two ports
    close_in, close_out = _band(0.0, 0.09, outer=0.092), _band(0.0, 0.10, outer=0.11)
    assert len(drop_stacked_rings([close_in, close_out])) == 2
    # a ring whose outer extent is unknown joins nothing
    assert len(drop_stacked_rings([_band(0.0, 0.05), _band(0.0, 0.10, outer=0.11)])) == 2


def test_bands_chain_through_each_other_and_a_face_drawn_twice_is_one():
    from meshpipeline.cad.scout import drop_stacked_rings
    # duct_radius_elbow's real end: the lip (hole 450, outer 452), the gasket face (400 / 450)
    # and the chamfer (396 / 400) - the chamfer does not fill the lip's hole, but it fills the
    # face's, and the face fills the lip's: one group, the chamfer's hole
    lip, face, chamfer = _band(0.0, 0.45, outer=0.452), _band(0.0, 0.40, outer=0.45), _band(0.0, 0.396, outer=0.40)
    for order in ([lip, face, chamfer], [chamfer, lip, face], [face, chamfer, lip]):
        kept = drop_stacked_rings(order)
        assert len(kept) == 1 and kept[0].wh == (0.396, 0.396), order
    # duct_square_round's end: three faces with the same hole and different outers
    same = [_band(0.0, 0.296, outer=0.358), _band(0.0, 0.296, outer=0.30), _band(0.0, 0.296, outer=0.344)]
    assert len(drop_stacked_rings(same)) == 1


def test_rings_facing_the_same_way_but_a_duct_apart_or_side_by_side_are_two_mouths():
    from meshpipeline.cad.scout import drop_stacked_rings
    # two mouths of a manifold's branches pointing the same way, one 0.5 m behind the other
    assert len(drop_stacked_rings([_band(0.0, 0.2), _band(0.5, 0.2)])) == 2
    # two mouths in one plane, beside each other
    assert len(drop_stacked_rings([_band(0.0, 0.2), _band(0.0, 0.2, y=0.3)])) == 2
    # a disc over a ring is not a band: a fluid body's cap is left alone
    assert len(drop_stacked_rings([_band(0.0, 0.2), _band(0.0, 0.15, kind="disc")])) == 2
    # facing opposite ways is the flange-twin rule's business, not this one
    assert len(drop_stacked_rings([_band(0.0, 0.2), _band(0.0, 0.18, nx=1.0)])) == 2


# ------------------------------------------------- bodies, walls that are not mouths, false ports ----
def test_an_elliptical_extrusion_is_a_body_not_a_fluid_passage(tmp_path):
    """A wing-shaped solid has two flat ends, like the water in a pipe. Its ends are neither round
    nor rectangular, so they are not mouths: the part reads as a body in a flow."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.gp import gp_Elips, gp_Vec

    ellipse = gp_Elips(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 1, 0)), 60.0, 8.0)     # chord 120, thickness 16
    wire = BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(ellipse).Edge()).Wire()
    wing = BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(wire).Face(), gp_Vec(0, 400, 0)).Shape()
    r = _scout(_write(wing, tmp_path / "wing.step"))
    assert (r.input_kind, r.flow) == ("solid-body", "external")
    # its two flat ends are what it would open at if the fluid flowed through it: kept, not proposed
    assert r.seed_point is None and len(r.openings) == 2


def test_a_rectangular_fluid_elbow_keeps_its_two_mouths_and_drops_its_side_walls(tmp_path):
    """The fluid in a mitred rectangular elbow: every face is flat. The side walls come in pairs
    that face each other across the duct's width; the two mouths have no such partner."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.gp import gp_Vec

    outline = BRepBuilderAPI_MakePolygon()                 # an L, 60 wide, legs 300 long, one prism
    for x, y in ((0, 0), (300, 0), (300, 300), (240, 300), (240, 60), (0, 60)):
        outline.Add(gp_Pnt(float(x), float(y), 0.0))
    outline.Close()
    elbow = BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(outline.Wire()).Face(), gp_Vec(0, 0, 40)).Shape()
    r = _scout(_write(elbow, tmp_path / "rect_elbow.step"))
    assert (r.input_kind, r.flow) == ("fluid-domain", "internal")
    assert len(r.openings) == 2
    assert {o.shape for o in r.openings} == {"rectangle"}
    ends = sorted(round(o.centroid[0], 3) for o in r.openings)
    assert ends == [0.0, 0.27]                      # x = 0 (leg 1's mouth) and x = 270 (leg 2's)


def test_a_flanges_back_face_is_not_a_port(tmp_path):
    """A flanged pipe wall: the flange's back face is a ring too, but it looks at the pipe it is
    bolted to, not away from it. Two openings, not three."""
    tube = BRepAlgoAPI_Cut(_cyl(50.0, 300.0), _cyl(40.0, 300.0)).Shape()
    flange = BRepAlgoAPI_Cut(_cyl(80.0, 12.0), _cyl(40.0, 12.0)).Shape()
    r = _scout(_write(BRepAlgoAPI_Fuse(tube, flange).Shape(), tmp_path / "flanged.step"))
    assert (r.input_kind, r.flow) == ("body-surface", "internal")
    assert sorted(round(o.centroid[0], 3) for o in r.openings) == [0.0, 0.3]
    assert all(abs(o.equivalent_diameter - 0.08) < 0.002 for o in r.openings)


def test_an_orifice_plate_inside_a_pipe_is_not_a_port(tmp_path):
    """A plate with a hole set into the bore: its faces are rings whose rim is pipe wall all
    round, not air. The pipe still has exactly its two end openings."""
    tube = BRepAlgoAPI_Cut(_cyl(50.0, 300.0), _cyl(40.0, 300.0)).Shape()
    plate = BRepAlgoAPI_Cut(_cyl(40.0, 6.0, (150, 0, 0)), _cyl(15.0, 6.0, (150, 0, 0))).Shape()
    r = _scout(_write(BRepAlgoAPI_Fuse(tube, plate).Shape(), tmp_path / "orifice.step"))
    assert (r.input_kind, r.flow) == ("body-surface", "internal")
    assert sorted(round(o.centroid[0], 3) for o in r.openings) == [0.0, 0.3]


def test_a_short_fat_fluid_passage_keeps_both_mouths(tmp_path):
    """Two ends facing each other a diameter apart look like a wall pair; when they are all the
    part has, they are its mouths (a pipe stub, a short reducer's fluid)."""
    r = _scout(_fluid(tmp_path / "stub.step", r=40.0, length=56.0))
    assert (r.input_kind, r.flow) == ("fluid-domain", "internal")
    assert len(r.openings) == 2


def test_every_flat_face_stays_selectable_however_many_there_are(tmp_path):
    """The stage's "add an opening" snaps to any measured flat, probed or not."""
    r = _scout(_tee(tmp_path / "tee.step"))
    assert len(r.faces) >= r.planar_faces - 0 and len(r.faces) >= 3


# ------------------------------------------------ bodies that carry tubes, skins that carry flats ----
def _compound(*shapes):
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    comp = TopoDS_Compound()
    b = BRep_Builder()
    b.MakeCompound(comp)
    for s in shapes:
        b.Add(comp, s)
    return comp


def _small_tube(y: float):
    """A 6 mm exhaust tip: starts inside the body's tail, sticks 20 mm out of it along +x."""
    return BRepAlgoAPI_Cut(_cyl(3.0, 40.0, (180, y, 30)), _cyl(2.5, 40.0, (180, y, 30))).Shape()


def test_small_open_tubes_on_a_body_do_not_make_it_a_pipe_wall(tmp_path):
    """A body of several solids with two small open tubes at its tail - a car's exhaust tips. The
    tubes' ends are open rings, but 5 mm against a 60 mm thinnest side and on their own small
    solids: tubes on a body, not the ends of a passage. Read as a body in a flow, with a note."""
    body = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 200.0, 100.0, 60.0).Shape()
    r = _scout(_write(_compound(body, _small_tube(25.0), _small_tube(75.0)), tmp_path / "car.step"))
    assert r.flow == "external" and r.seed_point is None
    assert any("small open tubes" in n for n in r.notes)


def test_a_vessel_whose_small_nozzles_are_the_part_itself_stays_a_pipe_wall(tmp_path):
    """A tank wall with two small nozzles, all one solid: the nozzles are small against the tank,
    but they open the very part - the vessel is the passage. Internal, with both nozzles."""
    shell = BRepAlgoAPI_Cut(BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 200.0, 200.0, 200.0).Shape(),
                            BRepPrimAPI_MakeBox(gp_Pnt(4, 4, 4), 192.0, 192.0, 192.0).Shape()).Shape()
    nozzles = BRepAlgoAPI_Fuse(_cyl(7.0, 40.0, (190, 100, 100)), _cyl(7.0, 40.0, (10, 100, 100), (-1, 0, 0))).Shape()
    bores = BRepAlgoAPI_Fuse(_cyl(5.0, 40.0, (190, 100, 100)), _cyl(5.0, 40.0, (10, 100, 100), (-1, 0, 0))).Shape()
    vessel = BRepAlgoAPI_Cut(BRepAlgoAPI_Fuse(shell, nozzles).Shape(), bores).Shape()
    r = _scout(_write(vessel, tmp_path / "vessel.step"))
    assert (r.body_kind, r.flow) == ("pipe_wall", "internal")
    assert len(r.openings) == 2


def test_each_piece_of_a_pipe_drawn_in_pieces_is_a_real_share_of_it():
    """A pipe drawn as three solids end to end: each piece holds a third of the part, far above the
    minor-part share, so a small end ring on any piece still counts."""
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    from meshpipeline.cad.scout import MINOR_PART_SHARE, _volume_share

    pipe = _compound(*(BRepAlgoAPI_Cut(_cyl(6.0, 100.0, (100.0 * i, 0, 0)), _cyl(5.0, 100.0, (100.0 * i, 0, 0))).Shape()
                       for i in range(3)))
    solids, faces = [], []
    se = TopExp_Explorer(pipe, TopAbs_SOLID)
    while se.More():
        solids.append(TopoDS.Solid_s(se.Current()))
        se.Next()
    fe = TopExp_Explorer(pipe, TopAbs_FACE)
    while fe.More():
        faces.append(TopoDS.Face_s(fe.Current()))
        fe.Next()
    share = _volume_share(solids, faces, list(range(len(faces))))
    assert all(abs(v - 1.0 / 3.0) < 1e-6 for v in share.values())
    assert min(share.values()) >= MINOR_PART_SHARE


def test_a_small_tube_on_a_minor_part_is_not_proposed_beside_a_vessels_nozzles(tmp_path):
    """A tank with two small nozzles (all one solid) and a 3 mm tap on its own tiny solid: the
    nozzles open the part itself and stay its ports; the tap is an open ring too, but on a minor
    part - not proposed, and the note says why."""
    shell = BRepAlgoAPI_Cut(BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 200.0, 200.0, 200.0).Shape(),
                            BRepPrimAPI_MakeBox(gp_Pnt(4, 4, 4), 192.0, 192.0, 192.0).Shape()).Shape()
    nozzles = BRepAlgoAPI_Fuse(_cyl(7.0, 40.0, (190, 100, 100)), _cyl(7.0, 40.0, (10, 100, 100), (-1, 0, 0))).Shape()
    bores = BRepAlgoAPI_Fuse(_cyl(5.0, 40.0, (190, 100, 100)), _cyl(5.0, 40.0, (10, 100, 100), (-1, 0, 0))).Shape()
    vessel = BRepAlgoAPI_Cut(BRepAlgoAPI_Fuse(shell, nozzles).Shape(), bores).Shape()
    tap = BRepAlgoAPI_Cut(_cyl(2.0, 20.0, (100, 100, 195), (0, 0, 1)), _cyl(1.5, 20.0, (100, 100, 195), (0, 0, 1))).Shape()
    r = _scout(_write(_compound(vessel, tap), tmp_path / "tapped.step"))
    assert (r.body_kind, r.flow) == ("pipe_wall", "internal")
    assert sorted(round(o.centroid[0], 3) for o in r.openings) == [-0.03, 0.23]
    assert any("small open tube" in n for n in r.notes)


def test_flats_on_a_thin_skin_are_not_the_mouths_of_a_fluid_body(tmp_path):
    """A thin dome shell (0.5 mm) carrying three round pads: the pads' tops are round flats, clear
    ahead and a fair size, but under a millimetre of skin lies behind them - a panel's flats, not
    the ends of a fluid volume. The Supra's body shell gave three such "mouths" at its nose."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeSphere

    def dome(r):
        ball = BRepPrimAPI_MakeSphere(r).Shape()
        return BRepAlgoAPI_Cut(ball, BRepPrimAPI_MakeBox(gp_Pnt(-100, -100, -100), 200.0, 200.0, 100.0).Shape()).Shape()

    part = BRepAlgoAPI_Cut(dome(50.0), dome(49.5)).Shape()
    for az in (0.0, 120.0, 240.0):
        pol, a = math.radians(30.0), math.radians(az)
        n = (math.sin(pol) * math.cos(a), math.sin(pol) * math.sin(a), math.cos(pol))
        base = tuple(49.8 * c for c in n)
        pad = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*base), gp_Dir(*n)), 6.0, 0.5).Shape()
        part = BRepAlgoAPI_Fuse(part, pad).Shape()
    r = _scout(_write(part, tmp_path / "skin.step"))
    assert r.input_kind != "fluid-domain"
    # the pads have the skin's half millimetre behind them: not even kept as openings for a flip
    assert r.flow == "external" and r.openings == []


# ------------------------------------------------ flat pieces of the wall are not mouths (cad/flat_cut) ----
def _bend_and_leg(leg=80.0, bend_deg=30.0):
    """The fluid of a rectangular duct, 60 x 40: a 30-degree bend (curved inner and outer walls)
    running straight on into an 80 mm leg. The leg's two side walls are flat, but the bend's
    curved walls run on into them tangentially - they are wall, and they sit 60 mm apart, too far
    for the side-wall pairing to catch them (s_duct_001's square exit section, 2026-11-02)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeRevol
    from OCP.gp import gp_Ax1

    poly = BRepBuilderAPI_MakePolygon()
    for y, z in ((100, 0), (160, 0), (160, 40), (100, 40)):
        poly.Add(gp_Pnt(0.0, float(y), float(z)))
    poly.Close()
    section = BRepBuilderAPI_MakeFace(poly.Wire()).Face()
    bend = BRepPrimAPI_MakeRevol(section, gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)),
                                 math.radians(bend_deg)).Shape()
    return BRepAlgoAPI_Fuse(bend, BRepPrimAPI_MakeBox(gp_Pnt(0, 100, 0), leg, 60.0, 40.0).Shape()).Shape()


def test_a_flat_side_wall_the_curved_wall_runs_on_into_is_not_a_mouth(tmp_path):
    r = _scout(_write(_bend_and_leg(), tmp_path / "bend_leg.step"))
    assert len(r.openings) == 2
    ends = sorted(o.centroid[0] for o in r.openings)
    assert ends[1] == pytest.approx(0.080, abs=1e-4)      # the leg's end, x = 80 mm
    assert ends[0] < 0.0                                   # the bend's far end
    # the side walls at y = 100 and 160 mm are measured flats, not proposed
    assert not any(abs(o.centroid[1] - 0.100) < 1e-4 or abs(o.centroid[1] - 0.160) < 1e-4
                   for o in r.openings)


def test_runs_on_reads_the_wall_run_on_and_leaves_cuts_and_filleted_lips_alone():
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    from meshpipeline.cad.flat_cut import RUNS_ON_SHARE, edge_faces, runs_on_share

    def flats(shape):
        BRepMesh_IncrementalMesh(shape, 0.5, False, 0.3, True)
        m = edge_faces(shape)
        out = {}
        e = TopExp_Explorer(shape, TopAbs_FACE)
        while e.More():
            f = TopoDS.Face_s(e.Current())
            e.Next()
            s = BRepAdaptor_Surface(f)
            if s.GetType() == GeomAbs_Plane:
                n = s.Plane().Axis().Direction()
                out[(round(n.X(), 3), round(n.Y(), 3), round(n.Z(), 3), len(out))] = runs_on_share(f, m)
        return out

    duct = flats(_bend_and_leg())
    walls = [v for k, v in duct.items() if abs(k[1]) > 0.99]            # the leg's +-y side walls
    assert walls and all(v >= RUNS_ON_SHARE for v in walls)
    leg_end = [v for k, v in duct.items() if abs(k[0]) > 0.99]          # the leg's end, along x
    assert leg_end and all(v == 0.0 for v in leg_end)
    # a mouth whose lip is filleted: the fillet is tangent to the end face at the rim but turns
    # a quarter round, so the end stays a cut
    cyl = _cyl(40.0, 300.0)
    fillet = BRepFilletAPI_MakeFillet(cyl)
    e = TopExp_Explorer(cyl, TopAbs_EDGE)
    while e.More():
        fillet.Add(5.0, TopoDS.Edge_s(e.Current()))
        e.Next()
    ends = flats(fillet.Shape())
    assert ends and all(v < RUNS_ON_SHARE for v in ends.values())
