# Responsibility: Verify LOOSE-1 - a CAD file of solids with surfaces beside them that belong to no solid (the yacht
# of 11 Dec: 28 fittings meshed, 20,437 loose faces - 98.8% of its surface - left out, "Passed with notes"): the check
# counts the faces in no solid and their share of the surface area, takes its thinnest wall and hot spots from the
# solids it meshes, the stage and the chat say it, and the result is never a pass above LEFT_OUT_SHARE - with the
# share by area and the way out - while a stray loose face beside a clean solid stays a note; the size line says
# why the mesh is smaller than the part.
# Boundaries: small OpenCASCADE shapes (tests/surface_fixtures) and the result's pure readers; no run, no model call.
from __future__ import annotations

import pytest

from meshpipeline.application import fea_check, loose_surface
from meshpipeline.application import final_result as FR
from meshpipeline.cad.fea_measure import FACT_KEY
from meshpipeline.pipeline.engine_fallback import GATE_CONCERN

#: THE YACHT'S NUMBERS (job 6608e3fe, read from its own files): the original skin's 20,641 faces, the staged solids'
#: 204 faces in 28 solids, 21.5 m2 of 1,732 m2
YACHT = {"rule": "LOOSE-1", "solids": 28, "faces": 20641, "loose_faces": 20437, "area_share": 0.9876}
#: solids with a few stray sheets beside them: the corpus's one such case (ABC 00000184, 7 faces beside 36 solids)
STRAY = {"rule": "LOOSE-1", "solids": 36, "faces": 297, "loose_faces": 7, "area_share": 0.0193}
#: the corpus's smallest real one: one sheet beside 3 solids, 13.4% of the area (ABC 00000242)
SHEET = {"rule": "LOOSE-1", "solids": 3, "faces": 65, "loose_faces": 1, "area_share": 0.134}


def _facts(fact: dict | None, **record) -> dict:
    rec = {"measured": True, "bodies": 28, "thickness": {"min_mm": 4.0, "face": "Part_1_Face_2"}, **record}
    if fact is not None:
        rec[loose_surface.KEY] = fact
    return {"source_format": "3dm", "solids": 28, "bodies": 28, "scale_to_m": 0.001,
            "validity": {"clean": True, "kind": "brep", "reasons": []}, FACT_KEY: rec}


# ------------------------------------------------------------------------------- the check ----
def test_a_solid_with_a_sheet_beside_it_is_measured_and_its_measures_are_the_solids():
    pytest.importorskip("OCP.BRepPrimAPI")
    from tests import surface_fixtures as sx

    from meshpipeline.cad.fea_measure import measure_cad_surface

    shape = sx.compound([sx.box_solid(), sx.moved(sx.bracket(), (200.0, 0.0, 0.0))])
    record, surface = measure_cad_surface(shape, mm_per_unit=1.0)
    # the sheet's faces as the thinnest wall and a hot spot, as a whole-file measure would show them
    sheet = [n for n in surface.names if n not in surface.names[:6]]
    record["thickness"] = {"min_mm": 0.5, "face": sheet[0], "at_mm": [0, 0, 0]}
    record["faces"][sheet[0]]["thickness_min_mm"] = 0.5
    record["hot_spots"] = [{"id": "H1", "type": "fillet", "faces": [sheet[0]]},
                           {"id": "H2", "type": "sharp_corner", "faces": [surface.names[0]]}]
    record["counts"] = {"fillet": 1, "sharp_corner": 1}
    fact = loose_surface.measure(shape, record, surface)
    assert fact["solids"] == 1 and fact["loose_faces"] == 3 and fact["faces"] == 9
    assert 0.0 < fact["area_share"] < 0.5
    # the thinnest wall is the solid's, the sheet's kept apart
    assert record["thickness"]["face"] not in sheet and fact["thinnest_left_out"]["face"] == sheet[0]
    assert [h["id"] for h in record["hot_spots"]] == ["H2"] and fact["hot_spots_left_out"] == 1
    assert record["counts"] == {"sharp_corner": 1} and record["counts_with_loose"]["fillet"] == 1
    assert record[loose_surface.KEY] == fact and loose_surface.words(fact) in record["notes"]


def test_nothing_is_said_of_a_solid_alone_or_a_sheet_alone():
    pytest.importorskip("OCP.BRepPrimAPI")
    from tests import surface_fixtures as sx

    from meshpipeline.cad.fea_measure import measure_cad_surface

    for shape in (sx.box_solid(), sx.bracket()):
        record, surface = measure_cad_surface(shape, mm_per_unit=1.0)
        before = dict(record)
        assert loose_surface.measure(shape, record, surface) is None and record == before


def test_the_stage_says_the_share_and_the_way_out():
    f = _facts(YACHT)
    line = fea_check.clean_line(f, True, "")
    assert line == "98.8% of the model is loose surfaces - a solid mesh leaves them out"
    found = fea_check.warnings(f)
    assert found[0].startswith("20,437 of the 20,641 faces (98.8% of the model's surface area) belong to no solid")
    assert loose_surface.WAY_OUT in found[0]
    # a stray sheet: said, without the way out, and the short line is not taken over
    g = _facts(STRAY)
    assert loose_surface.WAY_OUT not in fea_check.warnings(g)[0]
    assert "loose surfaces" not in fea_check.clean_line(g, True, "")
    # a part without loose faces: as before
    assert not any("belong to no solid" in w for w in fea_check.warnings(_facts(None)))


def test_the_chat_is_given_the_fact(monkeypatch):
    from meshpipeline.agents.intake import reply_writer as RW
    from meshpipeline.application import geometry_check, model_spec

    monkeypatch.setattr(geometry_check, "read_check", lambda sid: {"status": "ready", "facts": _facts(YACHT)})
    monkeypatch.setattr(model_spec, "_facts", lambda sid: {"bodies": [{"name": "Mast Dome", "size_mm": [850, 850, 400]}]})
    monkeypatch.setattr(RW, "part_seen_of", lambda sid: None)
    got = RW.part_facts("s1")["surfaces_in_no_solid"]
    assert got["faces_in_no_solid"] == 20437 and got["share_of_surface_area"] == "98.8%"
    assert "never promise" in got["what_that_means"] and got["way_out"] == loose_surface.WAY_OUT


# ------------------------------------------------------------------------------- the result ----
def _outcome(fact, **kw) -> FR.RunOutcome:
    return FR.RunOutcome(executor_success=True, loose_surface=fact, **kw)


def test_most_of_the_model_left_out_is_never_a_pass():
    cav = FR.loose_surface_caveat(_outcome(YACHT))
    assert cav["kind"] == GATE_CONCERN and cav["gate"] == loose_surface.GATE
    assert cav["words"].startswith("The mesh left out 98.8% of the model's surface area: 20,437 faces that are in "
                                   "no solid. Only the 28 solids were meshed.")
    fr = {"status": "succeeded", "requirement_caveats": [cav, {"kind": FR.MEASURED_VERDICT, "outcome": "concerns"}]}
    assert FR.review_outcome_of(fr) == "delivered_with_concerns"
    assert FR.review_concerns_of(fr)[0].startswith("The mesh left out 98.8%")


def test_a_stray_loose_face_does_not_turn_a_good_mesh_into_a_fail():
    cav = FR.loose_surface_caveat(_outcome(STRAY))
    assert cav["kind"] == "loose_surface_note" and "1.9%" in cav["words"]
    fr = {"status": "succeeded", "requirement_caveats": [cav, {"kind": FR.MEASURED_VERDICT, "outcome": "passed"}]}
    assert FR.review_outcome_of(fr) == "passed"
    # nothing measured, nothing delivered, a failed gate: no note
    assert FR.loose_surface_caveat(_outcome(None)) is None
    assert FR.loose_surface_caveat(FR.RunOutcome(executor_success=False, loose_surface=YACHT)) is None
    assert FR.loose_surface_caveat(_outcome(YACHT, failed_gate="true_size")) is None


def test_the_size_line_says_why_the_mesh_is_smaller(monkeypatch):
    from meshpipeline.pipeline import true_size_gate

    words = ("Your part: 32,481 x 7,506 x 8,238 mm; the mesh: 23,566 x 7,482 x 7,554 mm. The mesh is 0.73 times the "
             "size of your part: check it is the part you meant.")
    monkeypatch.setattr(true_size_gate, "said", lambda ws: {"rule": "UNIT-7", "status": "near", "words": words,
                                                             "confirmed_mm": [1, 1, 1], "measured_mm": [1, 1, 1]})
    rec = FR.mesh_size_record(_outcome(YACHT, quality={"cells": 434453}), "/nowhere")
    ts = rec["true_size"]
    assert ts["status"] == "part_left_out" and "check it is the part you meant" not in ts["words"]
    assert ts["words"].endswith("It holds only the 28 solids: 98.8% of the model's surface area is loose surfaces it "
                                "left out.")
    # without the fact the line is as it was
    plain = FR.mesh_size_record(_outcome(None, quality={"cells": 434453}), "/nowhere")["true_size"]
    assert plain["status"] == "near" and plain["words"] == words


def test_the_chat_after_the_run_is_told_what_was_left_out():
    from meshpipeline.application import run_context

    cav = loose_surface.left_out_caveat(YACHT, delivered=True)
    block = run_context.build(status="succeeded", engine="gmsh", viewer=None,
                              final_result={"requirement_caveats": [cav]})
    left = block["left_out_of_the_mesh"]
    assert left["faces_in_no_solid"] == 20437 and left["share_of_surface_area_left_out"] == "98.8%"
    assert left["passed"] is False and "left_out_of_the_mesh" in block["where_each_part_came_from"]
    assert "left_out_of_the_mesh" not in run_context.build(status="succeeded", engine="gmsh", viewer=None,
                                                           final_result={})


def test_the_run_reads_the_fact_from_the_check(monkeypatch):
    from meshpipeline.application import geometry_check

    monkeypatch.setattr(geometry_check, "read_check", lambda sid: {"facts": _facts(YACHT)})
    assert loose_surface.for_run("s1") == YACHT
    assert loose_surface.for_run("") is None
    st = FR.RunOutcome.from_graph_state({"loose_surface": YACHT, "executor_success": True})
    assert st.loose_surface == YACHT


def test_the_check_measures_it_on_a_file_of_solids_and_surfaces(monkeypatch):
    pytest.importorskip("OCP.BRepPrimAPI")
    from types import SimpleNamespace

    from tests import surface_fixtures as sx

    from meshpipeline.application import geometry_check as GC
    from meshpipeline.cad import normalise, scout

    shape = sx.compound([sx.box_solid(), sx.moved(sx.bracket(), (200.0, 0.0, 0.0))])
    monkeypatch.setattr(GC, "_prepared_coordinates", lambda *a: (SimpleNamespace(), ""))
    monkeypatch.setattr(normalise, "occ_scale_transform", lambda p: SimpleNamespace(ScaleFactor=lambda: 0.001))
    monkeypatch.setattr(scout, "read_cad", lambda path: shape)
    _shape, record, _surface = GC._fea_measure_cad("x.step", None, None)
    fact = record[loose_surface.KEY]
    assert fact["solids"] == 1 and fact["loose_faces"] == 3
    # a solid alone: nothing
    monkeypatch.setattr(scout, "read_cad", lambda path: sx.box_solid())
    assert loose_surface.KEY not in GC._fea_measure_cad("x.step", None, None)[1]


def test_the_bar_sits_between_the_measured_stray_and_real_cases():
    assert STRAY["area_share"] < loose_surface.LEFT_OUT_SHARE < SHEET["area_share"]
    assert FR.loose_surface_caveat(_outcome(SHEET))["gate"] == loose_surface.GATE
