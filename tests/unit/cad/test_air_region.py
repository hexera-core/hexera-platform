"""AIR-tmp1..5: a file that is the air round a part is read by measurement - the enclosure and the body told apart,
how sure, which face the body touches - and the body comes out as a closed solid whose size is the part's; parts
that merely have inner faces are never read so."""
from __future__ import annotations

import pytest

pytest.importorskip("OCP")

from tests import air_region_shapes as S  # noqa: E402

from meshpipeline.cad import air_region as A  # noqa: E402


@pytest.fixture(scope="module")
def pos():
    return {**{f"{k}@mm": v for k, v in S.positives(1.0).items()}, **{f"{k}@m": v for k, v in S.positives(1e-3).items()}}


@pytest.fixture(scope="module")
def neg():
    return {**{f"{k}@mm": v for k, v in S.negatives(1.0).items()}, **{f"{k}@m": v for k, v in S.negatives(1e-3).items()}}


def test_every_air_region_is_read_as_one_with_the_touched_face_named(pos):
    for name, (shape, role) in pos.items():
        r = A.read(shape)
        assert r.found, (name, r.reason)
        assert r.ratio >= A.RATIO_ASK and r.confidence >= A.ASK, name
        if role:
            assert [s.role for s in r.sheets if s.role not in ("far", "reference")] == [role], (name, r.as_dict())


def test_no_part_with_inner_faces_is_read_as_air_and_the_doubtful_one_is_asked(neg):
    for name, shape in neg.items():
        r = A.read(shape)
        if name.startswith("solid_block_small_void"):
            # a block with a small sealed void looks like a box of air round a ball: asked, never proposed sure
            assert r.found and r.confidence < A.SURE and r.question, name
            continue
        assert not r.found, (name, r.as_dict())


def test_the_body_is_a_closed_solid_of_the_part_size_in_both_units(pos):
    for name in ("box_minus_sphere@mm", "cylinder_minus_naca_wing@m", "box_minus_ahmed_on_floor@mm",
                 "sheets_box_round_body@mm"):
        shape, _role = pos[name]
        r = A.read(shape)
        body, why = A.body_shape(shape, r)
        assert why == "" and A._solids(body), name
        # the body's size is the hollow's, never the enclosure's
        assert max(r.body_size) * 3 < max(r.enclosure_size), name


def test_a_half_body_cut_into_the_symmetry_face_is_mirrored_whole(pos, tmp_path):
    shape, _ = pos["half_box_minus_half_wing@mm"]
    S.write_step(shape, tmp_path / "half.step")
    rec = A.extract_body(tmp_path / "half.step", tmp_path / "body.step")
    assert rec["found"] and rec["mirrored"] and rec["closed"]
    r = rec["reading"]
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    from meshpipeline.cad.scout import read_cad
    bb = Bnd_Box()
    BRepBndLib.Add_s(read_cad(rec["path"]), bb, False)
    lo, hi = bb.Get()[:3], bb.Get()[3:]
    assert abs((hi[1] - lo[1]) - 1800.0) < 2.0          # 900 mm half span made 1800 mm whole
    assert r.roles("symmetry") and "mirrored" in A.user_line(rec)


def test_reference_sheets_round_a_half_wing_are_left_out_and_the_root_plane_is_its_symmetry(tmp_path):
    comp = S.half_wing_with_reference_sheets(1.0)
    r = A.read(comp)
    assert r.found and r.kind == "sheets_open" and r.confidence == A.SURE
    roles = sorted(s.role for s in r.sheets)
    assert roles == ["reference", "reference", "symmetry"], r.as_dict()
    assert max(r.body_size) < 1000.0 and max(r.enclosure_size) > 50_000.0
    S.write_step(comp, tmp_path / "sheets.step")
    rec = A.extract_body(tmp_path / "sheets.step", tmp_path / "body.step")
    assert rec["found"] and rec["mirrored"] and rec["closed"], rec["words"]
    line = A.user_line(rec)
    assert "left the sheets out" in line and "100,000" in line      # the sheets' size said apart from the part's


def test_the_body_file_keeps_the_unit_the_upload_declares(pos, tmp_path):
    from meshpipeline.cad.unit_evidence import parser_applied_unit
    from meshpipeline.contracts.geometry_units import LengthUnit
    shape, _ = pos["box_minus_sphere@mm"]
    S.write_step(S.scaled(shape, 1.0), tmp_path / "in_m.step", unit="M")
    rec = A.extract_body(tmp_path / "in_m.step", tmp_path / "body.step")
    assert rec["found"] and parser_applied_unit(rec["path"]) is LengthUnit.metre
    # read back, the body has the size it had in the upload (OCC reads both in millimetres)
    assert abs(max(rec["reading"].body_size) - 100.0) < 1.0


def test_a_file_that_is_one_flat_sheet_or_nothing_is_not_read():
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.gp import gp_Pln
    assert not A.read(BRepBuilderAPI_MakeFace(gp_Pln(), 0, 10, 0, 10).Face()).found


def test_the_rule_numbers_are_ordered():
    assert 1.0 < A.RATIO_ASK < A.RATIO_SURE and 0 < A.ASK < A.SURE <= 1.0 and 0.5 <= A.FILL_MIN < 1.0
