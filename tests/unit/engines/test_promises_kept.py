# Responsibility: Verify NOTE-35 / NOTE-36, PROMISES KEPT: one promise list from what the user was told was set (the
# model spec, the checklist, the requirements reading, the sizes typed with a pick), the readers' disagreements settled
# in favour of the user's own pick and number; each promise checked against what the solid planner is handed - mended
# where exact, else said and counted not met; the chat's short way says only what the run will do; a route that cannot
# be probed records each promise "not checked". Tonight's chain (dev, 11 Dec, exercise_jion.igs) is replayed from the
# run's own readings, with and without the readers' own fixes: either way the plan gets 0.5 mm on the 5 faces and 5 mm
# on the rest.
# Boundaries: the run's readings and model spec verbatim (its fea_plan.json, model_spec.json); no model, no mesh.
from __future__ import annotations

import copy

from meshpipeline.agents.intake import plan_talk as PT
from meshpipeline.engines import fea_part_sizes as PS
from meshpipeline.engines import fea_requirements as FR
from meshpipeline.engines import mesh_requirements as MR
from meshpipeline.engines import promises as PK

SAID = "on everything ive sslected here, mesh at 0.5mm"
FACE_IDS = ["Face_31", "Face_60", "Face_12", "Face_11", "Face_61"]
FACES = [{"id": f, "label": f"{f.replace('_', ' ')} · curved 13 × 6.54 mm",
          "sig": {"area_m2": 1e-4, "centroid_m": [0, 0, 0]}} for f in FACE_IDS]
NOTES = [{"text": "5 mm nominal element size"}, {"text": SAID, "faces": FACES}]
# the requirements reading as the run kept it, before any binding
READ = {"sizes": {"global_mm": 5.0, "growth": None, "max_edge_mm": None, "min_edge_mm": None},
        "local": [{"id": "r2", "mm": 0.5, "quote": SAID, "what": "size", "where": "everything ive sslected here"}],
        "rows": [{"asked": "global element size 5 mm", "field": "global", "id": "r1", "quote": "5 mm nominal element size"},
                 {"asked": "elements of 0.5 mm at everything ive sslected here", "field": "local", "id": "r2",
                  "quote": SAID}]}
# the checklist the user approved (state part_matches): the parts reader tied the words to the only part
CHECKLIST = {"status": "used", "features": {"Feature_14": ["Face_31", "Face_32"]}, "dropped": [],
             "entries": [{"ask": "size", "min_mm": 0.5, "max_mm": 0.5, "parts": ["Part_1"], "quote": SAID}]}
# the model spec as the run kept it (model_spec.json "read"): the face row's settings dropped, so no promise of its own
SPEC = {"version": 1, "bodies": {}, "faces": {}, "options": {"global_size_mm": 5.0},
        "brief": [{"id": "B2", "about": {"kind": "model", "ids": []}, "point": "Use 5 mm nominal element size throughout.",
                   "quote": "5 mm nominal element size", "status": "applied",
                   "set": [{"path": "options.global_size_mm", "value": 5}]},
                  {"id": "B3", "about": {"kind": "face", "ids": []}, "point": "Refine all selected faces to 0.5 mm.",
                   "quote": SAID, "status": "not_possible", "set": []}]}
WHOLE_5 = FR.whole_sizes({}, {"sizes": {"global_mm": 5.0}}, ["Part_1"], base_m=0.01)["Part_1"]


def _list():
    return PK.build(req=READ, spec=SPEC, checklist=CHECKLIST, notes=NOTES)


def test_the_list_holds_both_asks_once_and_the_pick_wins_over_the_parts_reader():
    got = _list()
    by_kind = {(p["kind"], bool(p["where"].get("whole"))): p for p in got["promises"]}
    pick, whole = by_kind[("size", False)], by_kind[("size", True)]
    assert len(got["promises"]) == 2
    assert pick["where"]["faces"] == FACE_IDS and pick["value"] == 0.5 and "pick" in pick["sources"]
    assert {"checklist", "notes"} <= set(pick["sources"]) and pick["told_as"] == "0.5 mm on the 5 faces you picked (" \
        + pick["told_as"].split("(", 1)[1]
    assert whole["value"] == 5.0
    # the readers' disagreement is caught here, before dispatch: the checklist said the whole part
    (d,) = got["disagreements"]
    assert d["quote"] == SAID and {"source": "checklist", "where": {"bodies": ["Part_1"]}, "value": 0.5} in d["others"]


def test_tonights_raw_chain_is_mended_before_meshing():
    # what the planner was handed tonight: the only part at 0.5 mm, from the pick's words, and no area for the faces
    sizes = {"Part_1": {"min_m": 0.0005, "max_m": 0.0005, "quote": SAID, "rest": False}}
    results, mended = PK.check_solid(_list()["promises"], sizes, req=READ, part_ids=["Part_1"])
    assert all(r["outcome"] == PK.MET for r in results), results
    assert next(r for r in results if r.get("mended"))["taken_off"] == 1
    area = next(v for v in mended.values() if v.get("faces"))
    assert area["faces"] == FACE_IDS and area["min_m"] == area["max_m"] == 0.0005
    assert "Part_1" not in mended
    # the caller gives the whole mesh's own size back to the part (fea_requirements.whole_sizes)
    again = FR.whole_sizes(mended, READ, ["Part_1"], base_m=0.01)
    assert again["Part_1"] == WHOLE_5


def test_tonights_chain_with_the_readers_fixed_needs_no_mending():
    req = MR.bind_picks(copy.deepcopy(READ), NOTES)
    ps = PS.without_picked_words({**CHECKLIST, "words": []}, NOTES, req)
    assert ps["entries"] == []
    sizes = {"Pick_1": {"min_m": 0.0005, "max_m": 0.0005, "faces": FACE_IDS}, "Part_1": dict(WHOLE_5)}
    results, mended = PK.check_solid(PK.build(req=req, spec=SPEC, checklist=CHECKLIST, notes=NOTES)["promises"],
                                     sizes, req=req, part_ids=["Part_1"])
    assert [r["outcome"] for r in results] == [PK.MET, PK.MET] and not any(r.get("mended") for r in results)
    assert mended == sizes


def test_a_whole_mesh_size_replaced_on_every_part_is_not_met_and_said_before_meshing():
    promises = PK.build(req={"sizes": {"global_mm": 5.0}, "rows": [
        {"id": "r1", "field": "global", "asked": "global element size 5 mm", "quote": "5 mm everywhere"}]})["promises"]
    sizes = {"Part_1": {"min_m": 0.001, "max_m": 0.001, "quote": "1 mm on the bracket"}}
    (r,), _ = PK.check_solid(promises, sizes, req={}, part_ids=["Part_1"])
    assert r["outcome"] == PK.NOT_MET and "given 1 mm instead" in r["said"] and "1 mm on the bracket" in r["said"]
    assert PK.lines([r]) == [r["said"]]


def test_a_shell_asked_for_one_part_on_a_solid_run_is_said_and_counted_not_met():
    # "make this part a shell" with a face of the only part picked: the reader set the body a shell; the run is solid
    spec = {"bodies": {"Part_1": {"treatment": "shell"}},
            "brief": [{"quote": "make this part a shell", "status": "applied",
                       "set": [{"path": "bodies.Part_1.treatment", "value": "shell"}]}]}
    got = PK.build(spec=spec, notes=[{"text": "make this part a shell", "faces": FACES[:1]}])
    (r,), _ = PK.check_solid(got["promises"], {}, req={}, part_ids=["Part_1"])
    assert r["outcome"] == PK.NOT_MET and "every part as a solid" in r["said"]
    rows = PK.settle([], {"results": [r]})
    assert MR.asks_tally({"rows": rows}) == {"total": 1, "missed": 1}


def test_an_element_order_the_solid_does_not_build_is_met_differently_with_why():
    spec = {"bodies": {"Part_1": {"element_order": 1, "name": "bracket"}},
            "brief": [{"quote": "first order elements", "status": "next_best",
                       "set": [{"path": "bodies.Part_1.element_order", "value": 1}]}]}
    (r,), _ = PK.check_solid(PK.build(spec=spec)["promises"], {}, req={}, part_ids=["Part_1"])
    assert r["outcome"] == PK.DIFFERENTLY and "10-node" in r["said"]
    # ...and with the notes' own reading asking linear too, the run builds what was asked: met
    (r,), _ = PK.check_solid(PK.build(spec=spec)["promises"], {}, req={"kind": {"order": "linear"}},
                             part_ids=["Part_1"])
    assert r["outcome"] == PK.MET


def test_a_count_through_the_wall_and_a_growth_rate_are_held_by_the_planners_controls():
    req = {"sizes": {"growth": 1.2}, "controls": {"wall_elements": {"value": 4, "id": "r2"}},
           "rows": [{"id": "r1", "field": "growth", "asked": "growth rate 1.2", "quote": "growth 1.2"},
                    {"id": "r2", "field": "control:wall_elements", "asked": "at least 4 elements through the wall",
                     "quote": "4 elements through the walls"}]}
    results, _ = PK.check_solid(PK.build(req=req)["promises"], {}, req=req, part_ids=["Part_1"])
    assert [r["outcome"] for r in results] == [PK.MET, PK.MET]
    lost = {**req, "controls": {}}
    results, _ = PK.check_solid(PK.build(req=req)["promises"], {}, req=lost, part_ids=["Part_1"])
    assert results[1]["outcome"] == PK.NOT_MET


def test_a_report_row_the_check_found_not_met_reads_not_met_whatever_the_mesh_said():
    rows = [{"id": "r1", "field": "local", "asked": "elements of 0.5 mm at the faces", "met": None, "applied": True,
             "delivered": "sizes in a named place are set part by part"}]
    kept = {"results": [{"id": "P1", "kind": "size", "outcome": PK.NOT_MET, "row": "r1", "quote": SAID,
                         "said": "You asked 0.5 mm on the 5 faces you picked: not done - ..."}]}
    (row,) = PK.settle(rows, kept)
    assert row["met"] is False and MR.bucket(row) == MR.NOT_MET and row["promise"] == "P1"


def test_the_chats_short_way_says_only_what_the_run_will_do():
    assert PT.plain_face_rows({"text": SAID, "faces": FACES}) is not None
    # "overall" says the whole mesh: the run never ties it to the pick, so the short way never says it did
    assert PT.plain_face_rows({"text": "2 mm overall", "faces": FACES}) is None
    assert PT.plain_face_rows({"text": "2 mm on these", "faces": FACES})[0]["size"] == "2 mm"
    assert PK.from_pick({"text": "2 mm on these", "faces": FACES})["where"]["faces"] == FACE_IDS


def test_a_route_that_cannot_be_probed_records_each_promise_not_checked(tmp_path):
    got = PK.not_checked(tmp_path, {"user_notes": NOTES}, route="flow", req=READ)
    assert got and all(r["outcome"] == PK.NOT_CHECKED for r in got)
    assert PK.read(tmp_path)["route"] == "flow"


def test_a_spec_face_whose_signature_does_not_match_the_part_as_meshed_is_never_sized_as_another_face(monkeypatch):
    # MESH-1g: sewing renumbered the faces; the spec's Face_31 is another face on the part as meshed
    from meshpipeline.cad import face_map as FM
    monkeypatch.setattr(FM, "same_face", lambda fm, name, sig, scale=1.0: name != "Face_31")
    spec = {"faces": {"Face_31": {"size_mm": 0.5}},
            "brief": [{"quote": SAID, "status": "applied", "set": [{"path": "faces.Face_31.size_mm", "value": 0.5}]}]}
    got = PK.build(spec=spec, notes=[{"text": SAID, "faces": FACES[:1]}])
    (p,) = got["promises"]
    assert p["sigs"] == {"Face_31": FACES[0]["sig"]}
    sizes = {"Spec_Face_1": {"min_m": 0.0005, "max_m": 0.0005, "faces": ["Face_31"]}, "Part_1": dict(WHOLE_5)}
    (r,), mended = PK.check_solid(got["promises"], sizes, req={}, part_ids=["Part_1"], fm=object())
    assert r["outcome"] == PK.NOT_MET and "could not be found on the part as meshed" in r["said"]
    assert "Spec_Face_1" not in mended and mended["Part_1"] == WHOLE_5
    # the same face matching: held as asked
    monkeypatch.setattr(FM, "same_face", lambda fm, name, sig, scale=1.0: True)
    (r,), mended = PK.check_solid(got["promises"], sizes, req={}, part_ids=["Part_1"], fm=object())
    assert r["outcome"] == PK.MET and "Spec_Face_1" in mended


def test_a_rules_zone_brought_finer_by_the_size_asked_holds_it_only_a_few_elements_deep(tmp_path):
    from meshpipeline.engines import fea_plan as P
    wall = {"id": "Z1", "kind": "wall", "faces": ["Face_31"], "size_m": 0.0005, "reach_m": 0.018,
            "user": "Pick_1", "rule_size_m": 0.004}
    own = {"id": "Z2", "kind": "wall", "faces": ["Face_7"], "size_m": 0.0005, "reach_m": 0.004,
           "user": "Part_1", "rule_size_m": 0.0005}
    plan = PK.held_reach(tmp_path, {"zones": [wall, own]})
    assert plan["zones"][0]["reach_m"] == P.AREA_REACH * 0.0005           # the pick's size, a few elements deep
    assert plan["zones"][1]["reach_m"] == 0.004                         # its own rule set its size: its reach kept
    assert PK.read(tmp_path)["reach_capped"][0]["zone"] == "Z1"


def test_the_whole_mesh_size_is_judged_away_from_the_users_own_finer_places(monkeypatch):
    import numpy as np
    sizes = np.array([0.0005] * 6 + [0.004] * 4)
    plan = {"base_size_m": 0.004, "zones": [{"kind": "wall", "size_m": 0.002, "faces": ["Face_1"]},
                                            {"kind": "area", "size_m": 0.0005, "faces": ["Face_31"], "user": "Pick_1"}]}

    def away(mesh, plan, face_tags=None):
        # every element is in some rules' zone (a thin-walled part); 6 lie at the user's own faces
        return np.zeros(10, bool) if len(plan["zones"]) > 1 else np.array([False] * 6 + [True] * 4)

    monkeypatch.setattr(FR, "away_from_refined", away)
    typical, used = FR._typical(object(), {"mean_edge": sizes}, plan, None, 1000.0)
    assert typical == 4.0 and used is False


def test_an_opened_parts_faces_are_named_for_the_cad_faces_they_came_from(tmp_path):
    import json

    import numpy as np

    from meshpipeline.engines import mark_measure as MM
    (tmp_path / "skins.json").write_text(json.dumps({"origin": [5, 9, 5]}))
    rows = {f"Face_{k}": np.array([[k, k, k]]) for k in (1, 2, 3)}
    got = MM.by_origin(rows, MM.skin_origin(tmp_path))
    assert sorted(got) == ["Face_5", "Face_9"] and len(got["Face_5"]) == 2
    assert MM.by_origin(rows, MM.skin_origin(tmp_path / "none")) is rows


def test_the_solid_drives_guard_mends_tonights_sizes_and_keeps_the_check_for_the_report(tmp_path, monkeypatch):
    import asyncio

    from meshpipeline.engines import fea_plan as P
    monkeypatch.setattr(P, "zones", lambda record, **k: [])
    monkeypatch.setattr(FR, "part_ids", lambda zones: ["Part_1"])
    state = {"user_notes": NOTES, "part_matches": CHECKLIST, "model_spec": SPEC}
    raw = {"Part_1": {"min_m": 0.0005, "max_m": 0.0005, "quote": SAID}}
    got = asyncio.run(PK.keep_solid(tmp_path, state, {"status": "used", "requirements": READ}, {"dropped": []},
                                    raw, {}, None, 0.05))
    assert next(v for v in got.values() if v.get("faces"))["faces"] == FACE_IDS
    assert got["Part_1"] == FR.whole_sizes({}, READ, ["Part_1"], base_m=P.base_size(0.05))["Part_1"]
    kept = PK.read(tmp_path)
    assert kept["route"] == "solid" and len(kept["results"]) == 2 and kept["disagreements"]
    # nothing promised: the sizes as given, untouched
    assert asyncio.run(PK.keep_solid(tmp_path / "x", {}, None, None, raw, {}, None, 0.05)) is raw


def test_the_report_settles_a_promise_the_check_found_not_met():
    from tests.unit.engines.test_promise_verdict import TONIGHT_PLACES, TONIGHT_PLAN, TONIGHT_REQ, _tets
    kept = {"route": "solid", "results": [{"id": "P1", "kind": "treatment", "outcome": PK.NOT_MET,
                                           "told_as": "shell on bracket", "said": "You asked shell on bracket: not done"}]}
    rep = FR.report(_tets(0.68), TONIGHT_REQ, places=TONIGHT_PLACES, plan=TONIGHT_PLAN, promises=kept)
    assert MR.asks_tally(rep) == {"total": 3, "missed": 2}
    assert MR.summary(rep).startswith("Of the 3 things you asked for: 0 met, 1 met differently, 2 not met")


def test_the_plan_cards_cost_plans_with_the_notes_and_the_same_check_as_the_run(monkeypatch):
    # the card said "about 360k, finest 0.442 mm" for the 104k built: its cost planned the pick's words on the part
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines import fea_plan as P
    from meshpipeline.engines import fea_plan_options as PO
    seen = {}
    raw = {"Part_1": {"min_m": 0.0005, "max_m": 0.0005, "quote": SAID}}

    def inputs(record, asked, part_sizes, surface, diag_m, **kw):
        seen["state"] = kw.get("state")
        return {"part_sizes": {"dropped": []}, "sizes": raw, "record": dict(record), "finer": []}

    def choice(state, record, surface, diag_m, **kw):
        seen["sizes"] = kw.get("sizes")
        return {"zones": []}, None

    monkeypatch.setattr(FD, "requirement_inputs", inputs)
    monkeypatch.setattr(FD, "size_choice", choice)
    monkeypatch.setattr(P, "zones", lambda record, **k: [])
    monkeypatch.setattr(FR, "part_ids", lambda zones: ["Part_1"])
    state = {"user_notes": NOTES}
    PO.requirements_plan({}, None, 0.05, asked={"status": "used", "requirements": READ}, part_sizes=None,
                         state=state)
    assert seen["state"]["user_notes"] == NOTES
    assert next(v for v in seen["sizes"].values() if v.get("faces"))["faces"] == FACE_IDS
    assert seen["sizes"]["Part_1"] == FR.whole_sizes({}, READ, ["Part_1"], base_m=P.base_size(0.05))["Part_1"]
