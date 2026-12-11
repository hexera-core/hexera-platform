# Responsibility: Verify NOTE-33 on the verdict: every typed ask ends as met, met differently or not met (no fourth
# bucket); a size placed in one place is asked against built there; a size for the whole mesh that held on no part is
# not met and says what replaced it; asks that could not be checked are never a pass. Tonight's run (dev, 11 Dec,
# exercise_jion.igs) replayed through the solid report reads "0 met, 1 met differently, 1 not met" -> amber headline.
# Boundaries: the run's own readings and plan facts (fea_plan.json), verbatim where it matters; a hand-made
# tetrahedral mesh stands for the built one. Nothing is meshed, no model is called.
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines import fea_requirements as FR
from meshpipeline.engines import mesh_requirements as MR
from meshpipeline.engines.gmsh.abaqus_deck import SolidMesh

SAID = "on everything ive sslected here, mesh at 0.5mm"
# the requirements reading as the run kept it (its fea_plan.json "requirements")
TONIGHT_REQ = {
    "sizes": {"global_mm": 5.0, "growth": None, "max_edge_mm": None, "min_edge_mm": None},
    "local": [{"id": "r2", "mm": 0.5, "quote": SAID, "what": "size", "where": "everything ive sslected here"}],
    "rows": [{"asked": "global element size 5 mm", "field": "global", "id": "r1", "quote": "5 mm nominal element size"},
             {"asked": "elements of 0.5 mm at everything ive sslected here", "field": "local", "id": "r2",
              "quote": SAID}]}
# the parts reading the plan held (fea_plan.json "part_sizes"): the words tied to the only part
TONIGHT_PLACES = {"status": "used", "features": {"Feature_14": ["Face_31", "Face_32"]}, "dropped": [],
                  "parts": [{"id": "Part_1", "name": "exercise part"}, {"id": "Feature_14", "feature": True}],
                  "entries": [{"ask": "size", "min_mm": 0.5, "max_mm": 0.5, "parts": ["Part_1"], "quote": SAID}]}
TONIGHT_PLAN = {"base_size_m": 0.0005, "growth": 1.3, "zones": [],
                "user_sizes": {"Part_1": {"max_m": 0.0005, "min_m": 0.0005, "quote": SAID, "rest": False}}}

REGULAR = [(0, 0, 0), (10, 0, 0), (5, 8.660254, 0), (5, 2.886751, 8.164966)]       # every edge 10 mm


def _tets(edge_mm: float, n: int = 10) -> SolidMesh:
    k = edge_mm / 10.0
    pts, els = [], []
    for _ in range(n):
        els.append([len(pts) + j + 1 for j in range(4)])
        pts += [tuple(c * k for c in p) for p in REGULAR]
    return SolidMesh(node_ids=np.arange(1, len(pts) + 1), xyz=np.array(pts, dtype=float) * 1e-3,
                     elements=np.array(els, dtype=np.int64), element_volume=np.ones(len(els), dtype=np.int64))


@pytest.mark.parametrize(("row", "want"), [
    ({"met": True}, MR.MET),
    ({"met": False}, MR.NOT_MET),
    ({"met": None, "applied": True, "delivered": "applied as a setting"}, MR.DIFFERENTLY),
    ({"met": None, "finer_than_asked": True}, MR.DIFFERENTLY),
    ({"met": None, "applied": False}, MR.NOT_MET),
    ({"met": None, "applied": False, "already_finer": True}, MR.DIFFERENTLY),
    ({"met": False, "aim_not_reached": True}, MR.DIFFERENTLY),
    ({"met": None, "unchecked": True}, MR.NOT_MET),
])
def test_every_row_is_one_of_three(row, want):
    assert MR.bucket(row) == want


def test_tonights_run_replayed_is_not_a_pass():
    rep = FR.report(_tets(0.68), TONIGHT_REQ, places=TONIGHT_PLACES, plan=TONIGHT_PLAN)
    rows = {r["id"]: r for r in rep["rows"]}
    glob, local = rows["r1"], rows["r2"]
    # the 5 mm held nowhere: not met, and what replaced it is said - never "its walls, holes and curves"
    assert glob["met"] is False and glob["replaced_mm"] == 0.5
    assert "replaced on the part by 0.5 mm" in glob["delivered"] and SAID in glob["delivered"]
    assert "walls, holes" not in glob["delivered"]
    # the place ask the whole part took: met differently, said so - never "applied as a setting", never met
    assert local["met"] is None and local["differently"] is True and FR.WHOLE_PART_WORDS in local["delivered"]
    assert MR.asks_tally(rep) == {"total": 2, "missed": 1}
    assert FR.summary(rep).startswith("Of the 2 things you asked for: 0 met, 1 met differently, 1 not met")


def test_tonights_tally_reads_as_asks_not_met_in_the_record_the_console_reads():
    from meshpipeline.application.final_result import MEASURED_VERDICT, asks_of, review_outcome_of
    rep = FR.report(_tets(0.68), TONIGHT_REQ, places=TONIGHT_PLACES, plan=TONIGHT_PLAN)
    record = {"status": "succeeded", "requirement_caveats": [
        {"kind": MEASURED_VERDICT, "outcome": "pass", "rule": "VER-3", "missed": [], "asks": MR.asks_tally(rep)}]}
    assert review_outcome_of(record) == "asks_not_met"
    asks = asks_of(record)                          # what GET .../review_asks hands ui/js/viewer/result_panel.js
    assert asks == {"missed": 1, "total": 2}
    assert MR.asks_missed_words(asks["missed"], asks["total"]) == "1 of the 2 things you asked for was not met"


def test_a_place_on_an_area_is_measured_there_and_the_whole_mesh_must_not_take_it():
    req = {"sizes": {"global_mm": 5.0}, "local": [{"id": "r2", "mm": 1.0, "quote": "1 mm at the bore", "what": "size",
                                                    "where": "the bore"}],
           "rows": [{"id": "r2", "field": "local", "asked": "elements of 1 mm at the bore", "quote": "1 mm at the bore"}]}
    places = {"status": "used", "features": {"Feature_2": ["Face_1"]},
              "parts": [{"id": "Part_1"}, {"id": "Feature_2", "feature": True, "name": "the bore"}],
              "entries": [{"ask": "size", "min_mm": 1, "max_mm": 1, "parts": ["Feature_2"], "quote": "1 mm at the bore"}]}
    mesh = _tets(1.0)
    mesh.faces = {1: np.array([[1, 2, 3]])}                               # Face_1: one triangle of 1 mm edges
    (row,) = FR.report(mesh, req, places=places, plan={"zones": []})["rows"]
    # 1 mm built on the bore - and the whole mesh is about 1 mm too, not the 5 mm asked for it: not met
    assert row["met"] is False and "the whole mesh took it too" in row["delivered"]
    mesh5 = _tets(5.0)
    mesh5.faces = {1: np.array([[1, 2, 3]]) }
    mesh5.xyz[:3] *= 0.2                                                   # the bore's triangle at about 1 mm
    (row,) = FR.report(mesh5, req, places=places, plan={"zones": []})["rows"]
    assert row["met"] is True and row["measured"] == pytest.approx(1.0, rel=1e-3)


def test_asks_that_could_not_be_checked_are_said_so_and_never_a_pass():
    rep = FR.unchecked(TONIGHT_REQ)
    assert MR.asks_tally(rep) == {"total": 2, "missed": 2, "unchecked": 2}
    assert all(MR.bucket(r) == MR.NOT_MET and MR.UNCHECKED_WORDS in r["delivered"] for r in rep["rows"])
    assert MR.asks_missed_words(2, 2, 2) == "the 2 things you asked for could not be checked"
    assert MR.asks_missed_words(3, 3, 1) == "2 of the 3 things you asked for were not met and 1 could not be checked"
    assert FR.unchecked(None) is None


def test_a_whole_mesh_size_from_the_model_spec_is_the_global_row():
    state = {"model_spec": {"options": {"global_size_mm": 5.0},
                            "brief": [{"quote": "5 mm elements", "set": [{"path": "options.global_size_mm",
                                                                          "value": 5}]}]}}
    sec = MR.with_spec(MR.section("none"), state, route="fea")
    (row,) = sec["requirements"]["rows"]
    assert row["field"] == "global" and sec["requirements"]["sizes"]["global_mm"] == 5.0
    rep = FR.report(_tets(5.0), sec["requirements"])
    assert rep["rows"][0]["met"] is True                 # it was told "not applied - a solid is meshed with tetrahedra"
