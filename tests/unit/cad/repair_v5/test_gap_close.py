"""CLOSE AIR GAPS (owner 2026-11-30) and fix #3 of the why-unrepaired analysis: an air gap is closed (any size, each
closure reviewed), a material wall is left to the check's thin-wall sizing; tweak never runs on one body; the splits
enter an air gap's row only where the facet sag can bridge the gap; the check's wall scan reaches the failing walls."""

from __future__ import annotations

import pytest

from meshpipeline.cad.repair_v4 import limits, seq
from meshpipeline.cad.repair_v4.local_verify import Defect
from meshpipeline.cad.repair_v4.ops import REGISTRY
from meshpipeline.cad.repair_v4.types import Site
from meshpipeline.cad.repair_v4.verdict import thin_sizing as TS
from meshpipeline.cad.repair_v5 import diagnose as D
from meshpipeline.cad.repair_v5 import gap_close as GC
from meshpipeline.cad.repair_v5 import loop as L
from meshpipeline.cad.repair_v5.result import BODIES_MERGED, GAP_CLOSED, GAP_OPENED, from_v5

# --- the cause kind --------------------------------------------------------------------------------------------


def _pair(gap: float, *, bodies: tuple = ("B1", "B1"), between: str | None = None, **geo: float) -> dict:
    p = {"a": "F1", "b": "F2", "gap_mm": gap, "body_a": bodies[0], "body_b": bodies[1], **geo}
    if between is not None:
        p["between"] = between
    return p


def test_a_wall_of_one_body_is_a_wall_and_its_row_never_closes_or_moves_it() -> None:
    # 37b6afa4cf69 (abc 0055_00555512): F279/F285, a 1.5875 mm tube wall of one solid, material between
    tube = _pair(1.5875, between="material", radius_a_mm=6.35, radius_b_mm=4.7625)
    assert GC.kind_of(tube, h_mm=43.71, diagonal_mm=437.1, coaxial=True) == "wall_coaxial"
    assert GC.kind_of(_pair(0.294, between="material"), h_mm=10.1, diagonal_mm=101.0, coaxial=False) == "wall"
    for kind in ("wall", "wall_coaxial"):
        ops = {r[0] for r in GC.ROWS[kind]}
        assert not ops & {"tweak", "conformalise", "fill_gap"}


def test_an_air_gap_is_closed_glue_only_a_slip_apart_tweak_only_two_bodies_not_coaxial() -> None:
    one = GC.kind_of(_pair(1.49, between="air"), h_mm=6.39, diagonal_mm=63.9, coaxial=False)
    assert one == "gap_one"
    assert GC.ROWS[one] == (("fill_gap",), ("open_gap",), ("defeature",))
    # unknown between (edge solutions only): the fill first (it measures the midpoints itself), then the wall's row
    unsure = GC.kind_of(_pair(1.5, between=None), h_mm=21.0, diagonal_mm=210.0, coaxial=False)
    assert unsure == "unsure"
    assert GC.ROWS[unsure] == (("fill_gap",), *GC.ROWS["wall"])
    assert GC.ROWS["unsure_coaxial"] == (("fill_gap",), *GC.ROWS["wall_coaxial"])
    slip = GC.kind_of(_pair(0.03, bodies=("B1", "B2")), h_mm=50.0, diagonal_mm=400.0, coaxial=False)
    assert slip == "gap_two_slip"
    assert GC.ROWS[slip] == (("conformalise",), ("fill_gap",), ("tweak",), ("open_gap",), ("fill_gap", "fuse"))
    # 80c009cb7456's F3/F6: 5.08 mm, r 233.7 / 228.6 at h 182.2 - 9 segments sag 14 mm, so the splits stay
    wide = GC.kind_of(_pair(5.08, bodies=("B1", "B2"), radius_a_mm=233.7, radius_b_mm=228.6), h_mm=182.2,
                      diagonal_mm=1822.0, coaxial=True)
    assert wide == "gap_two_coaxial_sag"
    assert GC.ROWS[wide] == (("split_aligned",), ("split_by_proximity",), ("fill_gap",), ("open_gap",),
                             ("fill_gap", "fuse"))
    assert GC.ROWS["gap_two_coaxial"] == (("fill_gap",), ("open_gap",), ("fill_gap", "fuse"))
    assert GC.kind_of(_pair(0.0, bodies=("B1", "B2")), h_mm=5.0, diagonal_mm=50.0, coaxial=False) is None


def test_no_row_of_one_body_offers_tweak() -> None:
    for kind, row in GC.ROWS.items():
        if kind.startswith(("wall", "unsure", "gap_one")):
            assert ("tweak",) not in row, kind
        assert len(row) <= 6, kind


def test_splits_enter_an_air_gap_row_only_when_the_facet_sag_can_bridge_the_gap() -> None:
    # a flat pair has no sag: no split can help (split_by_proximity itself declines "not curved enough")
    assert not GC.sag_bridges(_pair(0.14), 31.0)
    # r 20 mm at h 43.7: 7 segments, sag 1.98 mm - bridges 1.6 mm, not 3 mm
    assert GC.sag_bridges(_pair(1.6, radius_a_mm=20.0), 43.7)
    assert not GC.sag_bridges(_pair(3.0, radius_a_mm=20.0), 43.7)
    sag = GC.kind_of(_pair(1.6, bodies=("B1", "B2"), radius_a_mm=20.0, radius_b_mm=21.6), h_mm=43.7,
                     diagonal_mm=437.0, coaxial=True)
    assert sag == "gap_two_coaxial_sag"
    assert {"split_aligned", "split_by_proximity"} <= {r[0] for r in GC.ROWS[sag]}
    for kind, row in GC.ROWS.items():
        if kind.startswith("gap") and not kind.endswith("_sag"):
            assert not {r[0] for r in row} & {"split_aligned", "split_by_proximity", "split_angle"}, kind


def test_the_slip_size_is_the_one_definition_and_a_closure_moves_at_most_its_gap_and_margin() -> None:
    for diag in (10.0, 100.0, 5000.0):
        assert GC.slip_mm(diag) == pytest.approx(limits.coincidence_tolerance(diag))
    assert GC.move_limit_mm(2.0) == pytest.approx(3.2)


# --- the class table, diagnose and params_for ---------------------------------------------------------------------


def test_every_kind_has_its_row_in_the_class_table_and_the_kind_picks_it() -> None:
    for kind, row in GC.ROWS.items():
        assert L.CLASS_REPAIRS[f"close_faces:{kind}"] == row
    d = Defect("S@F1", "mesher", "other", ("F1",), member="gmsh_prod", cls="close_faces",
               cause={"kind": "gap_one", "coaxial": True})
    assert L.table_key(d) == "close_faces:gap_one"


def test_classify_site_puts_the_kind_on_a_close_faces_cause() -> None:
    site = Site("S@F1", "self_overlap", ["F1"], [], ["gmsh_default"], None,
                {"failures": [{"mesher": "gmsh_default", "error_kind": "overlapping_facets"}]}, None)
    pairs = [{"a": "F1", "b": "F2", "gap_mm": 0.294, "solid_a": 1, "solid_b": 1, "body_a": "B1", "body_b": "B1",
              "between": "air", "cross": {"gmsh_default": 3}}]
    cls, _rule, cause = D.classify_site(site, pairs=pairs, h_mm=10.0, hard=[], min_sicn={}, diagonal_mm=100.0)
    assert cls == "close_faces" and cause["kind"] == "gap_one" and cause["between"] == "air"


def test_tweak_takes_the_measured_pairs_two_bodies_over_a_defect_relocated_onto_one() -> None:
    d = Defect("S@B1", "mesher", "overlapping_facets", ("B1",), cls="close_faces",
               cause={"a": "F3", "b": "F9", "body_a": "B1", "body_b": "B2", "gap_mm": 0.02},
               measurement={"diagonal_mm": 50.0})
    assert seq.params_for("tweak", d) == (["B1", "B2"], {"max_mm": pytest.approx(0.05)})
    same = Defect("S@B1", "mesher", "overlapping_facets", ("B1",), cls="close_faces",
                  cause={"a": "F3", "b": "F9", "body_a": "B1", "body_b": "B1", "gap_mm": 0.02})
    with pytest.raises(seq.NoParameters):
        seq.params_for("tweak", same)


def test_fill_closes_any_size_and_the_glue_is_conformalise_only_a_slip_apart() -> None:
    d = Defect("S@F3", "mesher", "other", ("F3",), cls="close_faces",
               cause={"a": "F3", "b": "F9", "body_a": "B1", "body_b": "B2", "gap_mm": 5.08},
               measurement={"diagonal_mm": 1822.0})
    assert seq.params_for("fill_gap", d) == (["F3", "F9"], {"max_mm": pytest.approx(1.6 * 5.08)})
    with pytest.raises(seq.NoParameters, match="slip apart"):
        seq.params_for("conformalise", d)
    near = Defect("S@F3", "mesher", "other", ("F3",), cls="close_faces",
                  cause={"a": "F3", "b": "F9", "body_a": "B1", "body_b": "B2", "gap_mm": 0.0122},
                  measurement={"diagonal_mm": 41.6})
    bodies, params = seq.params_for("conformalise", near)
    assert bodies == ["B1", "B2"]
    assert params == {"mode": "fragment", "fuzzy_mm": pytest.approx(1.1 * 0.0122)}
    assert seq.aim_reason("fill_gap", d) is None
    assert seq.aim_reason("conformalise", near) is None
    # one body: nothing to glue
    one = Defect("S@F3", "mesher", "other", ("F3",), cls="close_faces",
                 cause={"a": "F3", "b": "F9", "body_a": "B1", "body_b": "B1", "gap_mm": 0.0122},
                 measurement={"diagonal_mm": 41.6})
    with pytest.raises(seq.NoParameters):
        seq.params_for("conformalise", one)


def test_one_engine_the_closure_is_one_registered_op_and_the_glue_is_the_registrys_conformalise() -> None:
    # ONE ENGINE (owner 2026-11-30): repair_v5.gap_close is a menu, not an op; no copy of conformalise exists
    assert "glue_gap" not in REGISTRY
    assert GC.CLOSING_OPS == {"fill_gap"} and {"conformalise", "fuse"} <= GC.JOINING_OPS
    assert GC.OPENING_OPS == {"open_gap"}
    assert not hasattr(GC, "OPS")
    for kind, row in GC.ROWS.items():
        assert all(op in REGISTRY for repair in row for op in repair), kind


def test_the_closing_ops_are_registered_class_only_with_no_size_limit() -> None:
    for name in GC.CLOSING_OPS:
        op = REGISTRY[name]
        assert op.v5_class_only
        assert "maximum" not in op.params_schema["properties"]["max_mm"]
    # search_ai's proposer still sees tweak with its slip bound: its surface is unchanged
    assert REGISTRY["tweak"].params_schema["properties"]["max_mm"]["maximum"] == 0.1


# --- contact repair (2026-11-30): (a) conformal by the fill, (b) open a clearance, (c) fuse after the fill -------


def test_every_air_gap_row_offers_all_three_contact_answers_in_the_tournament() -> None:
    for kind, row in GC.ROWS.items():
        if not kind.startswith(("gap_one", "gap_two")):
            continue
        assert ("fill_gap",) in row and ("open_gap",) in row, kind
        if kind.startswith("gap_two") and kind != "gap_two_slip_sag":
            # the fuse is the last resort: last in the row, after the fill made the pair touch
            assert row[-1] == ("fill_gap", "fuse"), kind
        if kind.startswith("gap_one"):
            assert not any("fuse" in r for r in row), kind


def test_the_clearance_is_the_facet_sag_both_faces_can_bridge_with_a_margin_or_twice_a_flat_gap() -> None:
    # the shaft in its bore (f9501251fb30): F9 r 6.096 / F21 r 6.35, 0.2538 mm apart, h 43.71 -> 7 segments each
    shaft = {"gap_mm": 0.2538, "radius_a_mm": 6.096, "radius_b_mm": 6.35, "h_mm": 43.71}
    sag = sum(r * (1 - __import__("math").cos(__import__("math").pi / 7)) for r in (6.096, 6.35))
    assert GC.clearance_mm(shaft, None) == pytest.approx(limits.OPEN_GAP_SAG_MARGIN * sag)
    opened = GC.open_params(shaft, None)
    assert opened["clearance_mm"] > 1.0 and opened["max_mm"] == pytest.approx(
        GC.move_limit_mm(opened["clearance_mm"] - 0.2538))
    flat = {"gap_mm": 0.0828, "h_mm": 43.71}
    assert GC.clearance_mm(flat, None) == pytest.approx(limits.OPEN_GAP_MIN_GAPS * 0.0828)
    assert GC.clearance_mm({"gap_mm": 0.0}, 10.0) is None


def test_open_gap_and_the_fuse_are_aimed_at_the_close_pair() -> None:
    d = Defect("S@F9", "mesher", "overlapping_facets", ("F9",), cls="close_faces",
               cause={"a": "F9", "b": "F21", "body_a": "B2", "body_b": "B3", "gap_mm": 0.2538,
                      "radius_a_mm": 6.096, "radius_b_mm": 6.35, "h_mm": 43.71})
    faces, params = seq.params_for("open_gap", d)
    assert faces == ["F9", "F21"] and params == GC.open_params(d.cause, 43.71)
    assert seq.aim_reason("open_gap", d) is None
    assert seq.params_for("fuse", d) == (["B2", "B3"], {"fuzzy_mm": 0.0})
    one = Defect("S@F9", "mesher", "other", ("F9",), cls="close_faces",
                 cause={"a": "F9", "b": "F21", "body_a": "B2", "body_b": "B2", "gap_mm": 0.2538})
    with pytest.raises(seq.NoParameters):
        seq.params_for("fuse", one)


def test_one_engine_open_gap_is_the_fill_kernel_the_other_way() -> None:
    fill, open_ = REGISTRY["fill_gap"], REGISTRY["open_gap"]
    assert open_.v5_class_only and type(open_).apply is type(fill).apply      # one apply, one kernel fn
    assert set(open_.params_schema["required"]) == {"clearance_mm", "max_mm"}
    assert "maximum" not in open_.params_schema["properties"]["clearance_mm"]


# --- review ------------------------------------------------------------------------------------------------------


def _verdict(clean: bool = True, dev: float = 0.0) -> object:
    faithful = type("F", (), {"max_dev_mm": dev, "volume_ratio": 1.0, "bbox_ratio": 1.0})()
    return type("V", (), {"clean": clean, "panel": [], "faithful": faithful})()


def test_a_delivered_closure_goes_to_review_whatever_layer_3_measured() -> None:
    kw = {"choice": "v5", "input_verdict": _verdict(False), "history": (), "matches": (), "seconds": 1.0,
          "spend_usd": 0.0}
    closed = from_v5(final_verdict=_verdict(dev=0.01), delivered=True, gap_closed=True, **kw)
    assert GAP_CLOSED in closed.flags and closed.needs_review and not closed.auto_accepted
    plain = from_v5(final_verdict=_verdict(dev=0.01), delivered=True, **kw)
    assert GAP_CLOSED not in plain.flags and not plain.needs_review
    assert GAP_CLOSED not in from_v5(final_verdict=_verdict(False), delivered=False, gap_closed=True, **kw).flags


def test_closed_any_reads_the_delivered_history() -> None:
    assert GC.closed_any([{"op": "split_angle"}, {"op": "fill_gap"}])
    assert not GC.closed_any([type("Diff", (), {"op": "tweak"})()])
    assert GC.opened_any([{"op": "open_gap"}]) and not GC.opened_any([{"op": "fill_gap"}])


def test_an_opening_and_a_merge_of_bodies_go_to_review() -> None:
    kw = {"choice": "v5", "input_verdict": _verdict(False), "history": (), "matches": (), "seconds": 1.0,
          "spend_usd": 0.0}
    opened = from_v5(final_verdict=_verdict(dev=0.01), delivered=True, gap_opened=True, **kw)
    assert GAP_OPENED in opened.flags and opened.needs_review
    merged_v = _verdict(dev=0.0)
    merged_v.faithful.bodies_before, merged_v.faithful.bodies_after = 7, 6
    merged = from_v5(final_verdict=merged_v, delivered=True, **kw)
    assert BODIES_MERGED in merged.flags and merged.needs_review
    kept_v = _verdict(dev=0.0)
    kept_v.faithful.bodies_before, kept_v.faithful.bodies_after = 7, 7
    assert BODIES_MERGED not in from_v5(final_verdict=kept_v, delivered=True, **kw).flags


def test_the_closure_flag_has_customer_words() -> None:
    from meshpipeline.contracts.repair_plain import FLAG_WORDS

    assert {GAP_CLOSED, GAP_OPENED, BODIES_MERGED} <= set(FLAG_WORDS)


# --- the check's wall scan --------------------------------------------------------------------------------------


def test_box_separation_is_zero_when_boxes_meet_and_the_gap_between_them_otherwise() -> None:
    assert TS.box_separation((0, 0, 0, 1, 1, 1), (0.5, 0.5, 0.5, 2, 2, 2)) == 0.0
    assert TS.box_separation((0, 0, 0, 1, 1, 1), (1, 4, 1, 2, 5, 2)) == pytest.approx(3.0)
    assert TS.box_separation((0, 0, 0, 1, 1, 1), (4, 5, 1, 5, 6, 2)) == pytest.approx(5.0)


def test_the_wall_scan_reads_past_corners_and_its_version_moved() -> None:
    assert TS.config()["version"] >= 10
    assert TS.WALL_SCAN_FACTOR * TS.MAX_WALLS >= 208     # 37b6afa4cf69: its wall is read after 184 corners
