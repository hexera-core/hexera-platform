# Responsibility: Pin PLAN-hex8 (a part no one sweep makes of bricks - an L-bracket drilled in both legs, a U-channel,
# a drilled boss on a side - is cut into swept blocks that share a face node for node, all bricks), PLAN-hex9 (a ring
# run out to a step line or an edge keeps every corner under 135 degrees) and NOTE-spec22 (a finer size set in one
# place of a brick part is used for the whole part, said). Generated shapes only.
# Boundaries: the layout (engines/plate_ring_grid) is pure; the builds run the product's own model builder.
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines import plate_ring_grid as rg

HEX = {"bodies": {"Part_1": {"treatment": "solid_hex"}}}


def _angles(uv, q):
    p = uv[q]
    out = np.zeros((len(q), 4))
    for k in range(4):
        a, b = p[:, (k + 1) % 4] - p[:, k], p[:, (k - 1) % 4] - p[:, k]
        c = (a * b).sum(axis=1) / np.linalg.norm(a, axis=1) / np.linalg.norm(b, axis=1)
        out[:, k] = np.degrees(np.arccos(np.clip(c, -1.0, 1.0)))
    return out


def _aspect(uv, q):
    e = np.linalg.norm(uv[q] - np.roll(uv[q], 1, axis=1), axis=2)
    return float((e.max(axis=1) / e.min(axis=1)).max())


@pytest.mark.parametrize("size", [1.0, 2.0, 3.0, 5.0])
def test_a_ring_run_out_to_a_step_keeps_every_corner_under_135(size):
    """PLAN-hex9: before, a hole 0.6 - 1.7 elements from a step line opened a cell beside its ring to 137 - 150
    degrees (2.5 mm at 2 mm: 145.8). Every gap a ring is laid out at, at four sizes."""
    laid = 0
    for gap in (0.6, 0.9, 1.2, 1.6, 2.0, 2.5, 3.0, 3.4, 3.8, 4.5, 5.5, 7.0):
        try:
            uv, q, rec = rg.mesh((0.0, 100.0, 0.0, 60.0), [rg.Circle(45.0 - gap, 30.0, 5.0)], size, hard_u=(50.0,))
        except rg.NoLayout:
            continue
        laid += 1
        a = _angles(uv, q)
        assert a.max() < 132.0 and a.min() > 38.0, (gap, size, a.max(), a.min())
        assert _aspect(uv, q) < 5.0, (gap, size)
        u = uv[q][:, :, 0]
        assert not ((u.min(axis=1) < 50.0 - 1e-9) & (u.max(axis=1) > 50.0 + 1e-9)).any()     # no quad across the step
    assert laid >= 8


def test_a_free_ring_is_the_ring_it_was():
    """PLAN-hex9 changes a ring run out to an edge only: a hole with room all round keeps its round ring."""
    uv, q, rec = rg.mesh((0.0, 100.0, 0.0, 60.0), [rg.Circle(30.0, 30.0, 6.0)], 2.0)
    ring = rec["rings"][0]
    assert ring["to_edge"] == [] and ring["layers"] == 1
    assert ring["width"][1] - ring["width"][0] < 1e-9             # one width all round: a circle
    assert _angles(uv, q).max() < 126.0


def test_lines_given_by_another_block_are_the_grid_and_a_shared_face_is_held():
    """PLAN-hex8: the lines a neighbouring block gives are used as they are; nodes in a frozen rectangle stay on the
    grid; an edge of a neighbouring block is a line of the grid a ring may sit across; no ring reaches a shared face."""
    given = [0.0, 1.5, 3.5, 6.0, 8.0, 10.0]
    uv, q, rec = rg.mesh((0.0, 10.0, 0.0, 40.0), [rg.Circle(5.0, 25.0, 2.0)], 2.0, lines_u=given,
                         frozen=((0.0, 10.0, 0.0, 0.0),))
    assert rec["lines"][0] == pytest.approx(given)
    low = uv[np.abs(uv[:, 1]) < 1e-9]
    assert sorted(low[:, 0].tolist()) == pytest.approx(given)     # the shared edge's nodes: the given lines
    # an edge of the block beside this one, 1 mm from where the ring's own line would be: still a line of the grid
    uv, q, rec = rg.mesh((0.0, 80.0, 0.0, 60.0), [rg.Circle(55.0, 30.0, 5.0)], 2.0, must_u=(25.0, 55.0),
                         frozen=((25.0, 55.0, 60.0, 60.0),))
    top = uv[np.abs(uv[:, 1] - 60.0) < 1e-9][:, 0]
    assert np.abs(top - 25.0).min() < 1e-9 and np.abs(top - 55.0).min() < 1e-9
    assert _angles(uv, q).max() < 135.0
    with pytest.raises(rg.NoLayout):                              # a ring on a shared face
        rg.mesh((0.0, 80.0, 0.0, 60.0), [rg.Circle(40.0, 52.0, 5.0)], 2.0, frozen=((25.0, 55.0, 60.0, 60.0),))
    with pytest.raises(rg.NoLayout):                              # given lines that do not span the section
        rg.mesh((0.0, 10.0, 0.0, 40.0), [], 2.0, lines_u=[1.0, 5.0, 10.0])


def _shape(name):
    from tests.fea_fixtures import _box, _cut, _cyl, _fuse

    if name in ("l_bracket", "l_bracket_holes_apart"):
        s = _fuse(_box(0, 0, 0, 80, 50, 10), _box(0, 0, 10, 10, 50, 50))
        for y in (15, 35):
            s = _cut(s, _cyl(50, y, 0, 4.0, 10.0))                 # through the flat leg
        for y, r in (((15, 4.0), (35, 4.0)) if name == "l_bracket" else ((12, 3.0), (31, 5.0))):
            s = _cut(s, _cyl(0, y, 40, r, 10.0, axis=(1, 0, 0)))  # through the upright leg
        return s, 2
    if name == "u_channel":
        s = _box(0, 0, 0, 90, 50, 8)
        for x in (0, 80):
            s = _fuse(s, _box(x, 0, 8, 10, 50, 40))
        for y in (15, 35):
            s = _cut(s, _cyl(45, y, 0, 4.0, 8.0))
            s = _cut(s, _cyl(0, y, 30, 4.0, 90.0, axis=(1, 0, 0)))
        return s, 3
    if name == "t_bracket":
        s = _fuse(_box(0, 0, 0, 100, 50, 8), _box(45, 0, 8, 10, 50, 40))
        for x in (20, 80):
            s = _cut(s, _cyl(x, 25, 0, 4.0, 8.0))
        return _cut(s, _cyl(0, 25, 30, 5.0, 100.0, axis=(1, 0, 0))), 2
    # a drilled block with a drilled boss on its side (one side, or two different sides)
    s = _box(0, 0, 0, 80, 60, 30)
    for x, y in ((20, 30), (55, 30)):
        s = _cut(s, _cyl(x, y, 0, 5.0, 30.0))
    s = _cut(_fuse(s, _box(80, 15, 5, 25, 30, 20)), _cyl(92, 0, 15, 4.0, 60.0, axis=(0, 1, 0)))
    if name == "side_boss":
        return s, 2
    s = _fuse(s, _box(25, 60, 8, 30, 20, 16))
    return _cut(s, _cyl(0, 70, 16, 3.5, 80.0, axis=(1, 0, 0))), 3


def _build(tmp_path, shape, size=2.0, **kw):
    from meshpipeline.engines import model_build as MB
    from meshpipeline.engines import plate_prism as pp
    from meshpipeline.engines import solid_shape as SS

    m, rec = MB.build(None, tmp_path, names=["Part_1"], spec_raw=HEX, solids=[pp.solids_of(shape)[0]],
                      whole_size_mm=size, **kw)
    return m, rec["bodies"]["Part_1"], SS.measure(m)


@pytest.mark.parametrize("name", ["l_bracket", "l_bracket_holes_apart", "u_channel", "t_bracket", "side_boss",
                                  "boss_two_sides"])
def test_a_part_of_swept_blocks_that_meet_at_a_face_is_all_bricks(tmp_path, name):
    """PLAN-hex8: before, the L-bracket drilled in both legs was 47% bricks with 8,340 tetrahedra and 666 pyramids
    round a knotted section (tetrahedron scaled Jacobian 0.057). Six shapes of the class, each all bricks, the
    blocks sharing their faces node for node."""
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from meshpipeline.engines.plate_fallback import free_area

    shape, blocks = _shape(name)
    m, b, sq = _build(tmp_path, shape)
    assert b["mesh"] == "swept hexahedra" and b["penta"] == 0 and b["hex_share"] == 1.0
    assert {blk.kind for blk in m.blocks} == {"CHEXA"}
    sb = b["swept_blocks"]
    assert sb["rule"] == "PLAN-hex8" and sb["blocks"] == blocks and sb["nodes_joined"] > 100
    assert abs(b["mesh_volume_mm3"] / b["cad_volume_mm3"] - 1.0) < 2e-3
    # one closed skin: the bricks' open faces add up to the part's own surface (a crack between two blocks would
    # add both its sides)
    from meshpipeline.engines import plate_prism as pp

    conn = np.vstack([np.asarray(blk.conn, int) for blk in m.blocks]) - 1      # (node ids are 1-based, in order)
    skin = free_area(np.asarray(m.xyz, float), {"CHEXA": conn})
    assert skin == pytest.approx(pp.area(pp.solids_of(shape)[0]), rel=0.01)
    fig = sq["figures"]
    assert sq["invalid"] == 0 and sq["past_any"] == 0             # every brick inside every shape limit
    assert fig["max_angle_quad"]["worst"] < 134.0 and fig["scaled_jacobian_brick"]["worst"] > 0.7


def test_a_part_that_is_not_cut_into_blocks_keeps_its_own_mesh_and_says_so(tmp_path):
    """Where it stops: a leg drilled along two directions sweeps along neither, so no cut leaves blocks that each
    sweep - the part keeps the route's bricks-and-tetrahedra mesh, named as that (never 'swept hexahedra'), and the
    line the user reads gives the counts."""
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from tests.fea_fixtures import _box, _cut, _cyl, _fuse

    from meshpipeline.engines import model_route as MRT
    from meshpipeline.engines import plate_blocks as pb
    from meshpipeline.engines import plate_prism as pp

    s = _fuse(_box(0, 0, 0, 80, 50, 10), _box(0, 0, 10, 10, 50, 50))
    s = _cut(s, _cyl(50, 25, 0, 4.0, 10.0))
    s = _cut(s, _cyl(0, 25, 30, 4.0, 10.0, axis=(1, 0, 0)))       # across the upright leg ...
    s = _cut(s, _cyl(5, 0, 48, 2.0, 50.0, axis=(0, 1, 0)))        # ... and along it
    assert pb.mesh(pp.solids_of(s)[0], tmp_path / "blocks", size_mm=2.0) is None and pb.mesh.last_why
    m, b, _sq = _build(tmp_path / "model", s)
    assert b["mesh"] == "swept hexahedra with a local tetrahedra fallback" and "swept_blocks" not in b
    assert {blk.kind for blk in m.blocks} >= {"CHEXA", "CTETRA"}
    result, told = MRT.outcome(HEX, {"bodies": {"Part_1": b}, "labels": {"Part_1": "Part 1"}})
    said = " ".join(told)
    assert "hex where it sweeps" in said and "tetrahedra" in said and "pyramids" in said


def test_a_finer_size_in_one_place_of_a_brick_part_is_used_for_the_whole_part_and_said(tmp_path):
    """NOTE-spec22: 'hex mesh, 4 mm' with 2 mm on a picked face - before, the 2 mm was dropped (told). Now the whole
    part is built at 2 mm and the line says so; a size that would pass 3 million bricks is held at that, said."""
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from tests.fea_fixtures import _box, _cut, _cyl

    from meshpipeline.engines import model_route as MRT

    plate = _cut(_box(0, 0, 0, 100, 60, 8), _cyl(50, 30, 0, 6.0, 8.0))
    spec = {**HEX, "faces": {"Part_1_Face_3": {"size_mm": 2.0}}}
    assert MRT.local_by_body(tmp_path, spec, ["Part_1"]) == {"Part_1": 2.0}
    assert MRT.local_by_body(tmp_path, HEX, ["Part_1"]) == {}
    m, b, sq = _build(tmp_path / "a", plate, size=4.0, local_mm={"Part_1": 2.0})
    assert b["local_as_whole"] == {"rule": "NOTE-spec22", "asked_mm": 2.0, "was_mm": 4.0, "built_mm": 2.0,
                                   "capped": False}
    assert b["size_mm"] == 2.0 and b["mesh"] == "swept hexahedra"
    m4, b4, _ = _build(tmp_path / "b", plate, size=4.0)
    assert "local_as_whole" not in b4 and b["hexa"] > 5 * b4["hexa"]
    line = MRT.BRICK_LOCAL_WHOLE.format(name="Part 1", asked=2.0, was=4.0, built=2.0)
    assert "2 mm" in line and "whole part" in line and "4 mm before" in line
    # coarser in one place than the part's own size: the part keeps its size
    _, b6, _ = _build(tmp_path / "c", plate, size=4.0, local_mm={"Part_1": 6.0})
    assert "local_as_whole" not in b6 and b6["size_mm"] == 4.0
    # a size that would pass 3 million bricks: held there, and the record says so (the sizes only: nothing meshed)
    from meshpipeline.engines import model_build as MB
    from meshpipeline.engines import model_spec as msp
    from meshpipeline.engines import plate_prism as pp

    bodies, _f = MB.read_bodies(None, ["Part_1"], msp.read_spec(HEX), solids=[pp.solids_of(plate)[0]],
                                whole_size_mm=4.0, local_mm={"Part_1": 0.05})
    bc = bodies[0].record
    assert bc["local_as_whole"]["capped"] is True and 0.2 < bc["size_mm"] < 0.4
    capped = MRT.BRICK_LOCAL_CAPPED.format(name="Part 1", asked=0.05, was=4.0, built=bc["size_mm"])
    assert "3 million hexahedra" in capped and "0.05 mm" in capped


def test_an_asked_against_built_line_ends_in_one_full_stop():
    from meshpipeline.engines import mesh_requirements as MR

    row = {"asked": "hex mesh", "met": None, "differently": True,
           "delivered": "You asked a hex mesh: it is meshed with tetrahedra, with the sizes you set."}
    assert MR.line(row).endswith("sizes you set.") and not MR.line(row).endswith("..")
    assert MR.line({"asked": "size 2 mm", "met": True, "delivered": "about 1.97 mm"}) == "Size 2 mm: met - about 1.97 mm."
    assert MR.line({"asked": "size 2 mm", "met": False, "delivered": "3 mm."}) == "Size 2 mm: not fully met - 3 mm."
    said = MR.ask_said(row)                                        # the closing message's list
    assert said.startswith("Hex mesh: ") and said.endswith("sizes you set.") and not said.endswith("..")


def test_a_part_staged_in_metres_and_scaled_back_is_still_cut_into_blocks(tmp_path):
    """The real path: the pipeline stages the part in metres and the builder scales it back, which pads every
    bounding box by 1e-4 mm. The whole driver handed the L-bracket to tetrahedra for it (lab, 11 Dec)."""
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer

    from meshpipeline.engines import model_build as MB
    from meshpipeline.engines import plate_blocks as pb
    from meshpipeline.engines import plate_prism as pp

    shape, _n = _shape("l_bracket")
    w = STEPControl_Writer()
    w.Transfer(MB.scaled([shape], 0.001)[0], STEPControl_AsIs)
    w.Write(str(tmp_path / "metres.step"))
    r = STEPControl_Reader()
    r.ReadFile(str(tmp_path / "metres.step"))
    r.TransferRoots()
    solid = pp.solids_of(MB.scaled([r.OneShape()], 1000.0)[0])[0]
    got = pb.mesh(solid, tmp_path / "blocks", size_mm=2.0)
    assert got is not None, pb.mesh.last_why
    assert got[1]["blocks"] == 2 and len(got[0].hexa) == 7775 and not len(got[0].penta)


def test_a_part_staged_in_metres_still_gets_its_bricks_from_the_bricks_and_tetrahedra_mesh(tmp_path):
    """PLAN-hex10 (dev job 19ec1c38, 11 Dec, "hex mesh, 5 mm" on bosses on two sides): the real path pads every box
    by 1e-4 mm; the mixed mesh copied a cap onto the cap above by a shift taken from two boxes, 2e-4 mm too long,
    the mesher refused it and the whole part went to tetrahedra - while the lab made 1,357 bricks."""
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer

    from meshpipeline.engines import model_build as MB
    from meshpipeline.engines import plate_fallback as pf
    from meshpipeline.engines import plate_prism as pp

    shape, _n = _shape("boss_two_sides")
    w = STEPControl_Writer()
    w.Transfer(MB.scaled([shape], 0.001)[0], STEPControl_AsIs)
    w.Write(str(tmp_path / "metres.step"))
    r = STEPControl_Reader()
    r.ReadFile(str(tmp_path / "metres.step"))
    r.TransferRoots()
    solid = pp.solids_of(MB.scaled([r.OneShape()], 1000.0)[0])[0]
    lo, hi = pp.bbox(solid)
    assert (hi - lo)[2] > 30.0 + 1e-4                              # the padding that broke it is there
    got = pf.mesh_mixed(solid, pp.read(solid), tmp_path / "mixed", size_mm=5.0, whole_tets=False)
    assert len(got.blocks["CHEXA"]) > 1000 and len(got.blocks["CTETRA"]) > 0   # bricks where it sweeps
    # the level a cap stands at is the body's own, to the last digit
    assert pf._level_of(8.0001, [0.0, 8.0, 30.0], 1e-3) == 8.0 and pf._level_of(9.0, [0.0, 8.0, 30.0], 1e-3) == 9.0


def test_a_part_whose_rows_do_not_fit_at_the_size_asked_is_built_a_step_finer_and_says_so(tmp_path):
    """PLAN-hex11 (dev job 583b58ed, 11 Dec, "hex mesh, 5 mm" on bosses on two sides): at 5 mm a ring has no room
    beside a step, the block cut was refused and the part was given 1,406 bricks, 2,154 tetrahedra and 120 pyramids
    with 7 shape limits past - while at 4 mm it is 3,264 bricks. A layout refused for its SIZE is built at the first
    finer step that fits; the size built and why are in the record and said."""
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from meshpipeline.engines import model_route as MR
    from meshpipeline.engines import plate_blocks as pb
    from meshpipeline.engines import promises as PR

    shape, _n = _shape("boss_two_sides")
    m, made, sq = _build(tmp_path, shape, size=5.0)
    assert made["mesh"] == "swept hexahedra", made.get("fallback")
    assert sq["invalid"] == 0
    kinds = {b.kind: len(b.conn) for b in m.blocks}
    assert set(kinds) == {"CHEXA"} and kinds["CHEXA"] > 3000                       # all bricks, no tetrahedron
    fit = made["size_fitted"]
    assert (fit["rule"], fit["asked_mm"], fit["built_mm"]) == ("PLAN-hex11", 5.0, 4.0) and made["size_mm"] == 4.0
    # our own reasons ("NoLayout: ...") are the log's, never the record's
    assert "NoLayout" not in str(fit) and "refused" not in fit
    # said once by the route, with both numbers and why
    said = MR.BRICK_FITTED.format(name="Your part", built=4.0, asked=5.0, why=fit["why"])
    assert said == ("Your part: built at 4 mm, not the 5 mm you set - at 5 mm its rows and rings do not fit round "
                    "the part's holes and steps, and at 4 mm the whole part is hexahedra.")
    # the size row: met differently, never "met" and never a bare shortfall
    # (the measured size is put on the record by the route: 3.75 mm across on this part in the whole driver)
    row = PR._size_on_body(5.0, {**made, "built_mm": {"across": 3.75, "through": 4.0}}, "whole")
    assert row["met"] is None and row["differently"] is True and row["measured"] == 3.75
    assert row["delivered"].endswith("at 5 mm its rows and rings do not fit round the part's holes and steps, so the "
                                     "part is built finer and is all hexahedra")
    # a size that fits is built as asked, with no word of this
    _m2, made4, _sq4 = _build(tmp_path / "four", shape, size=4.0)
    assert "size_fitted" not in made4 and made4["size_mm"] == 4.0
    # refused for its shape, not its size: nothing finer is tried
    assert pb.size_refused(["cut 1, base 2 of 3: NoLayout: a hole stands in a corner of the section"])
    assert not pb.size_refused(["cut 1, base 1 of 2: _No: a block does not meet the base on a cut plane"])
    assert not pb.size_refused([])


def test_the_wedges_of_a_bricks_and_tetrahedra_mesh_are_said():
    """Dev, 11 Dec: the sentence left out the 44 wedges that the tile listed."""
    from meshpipeline.engines import model_route as MR

    assert MR.bricks_said(1406, 44) == "1,406 hexahedra and 44 wedges" and MR.bricks_said(1406, 0) == "1,406 hexahedra"
    said = MR.HEX_LOCAL.format(name="Your part", bricks=MR.bricks_said(1406, 44), tets=2154, pyr=120)
    assert said == ("Your part: hex where it sweeps (1,406 hexahedra and 44 wedges), 2,154 tetrahedra joined by 120 "
                    "pyramids round the spots that do not sweep.")
