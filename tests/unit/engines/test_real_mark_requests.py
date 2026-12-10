"""The four REAL "send a change back" requests the console POSTed on dev (build cdbba17ff, 10 Dec, part cs_00005044,
112 x 143 x 31 mm), replayed through the route's own calls and the requirements' code, with the readings that
reproduce, word for word, what those jobs said (lab replay: ~/mrlab on the lab VM, hexera_demo_work/mark_region/replay).

c1 "make the mesh a bit finer overall" (no mark): VER-mark16 / VER-mark20 - one step of every size, no "no limit" line.
c2 "make it finer here" at a spot: finer at the spot (it worked before; it must still).
c3 the "Coarser" button with Face 2 picked: coarser on that face, said as measured (VER-mark21).
c4 "better quality here" at a spot: VER-mark19 - the mark's own ask (quality) wins; no size from it, anywhere.
"""
from __future__ import annotations

import json

from meshpipeline.api.schemas.job import DisputeIn
from meshpipeline.application import change_request as CR
from meshpipeline.engines import fea_part_sizes as PS
from meshpipeline.engines import mark_measure as MM
from meshpipeline.engines import mesh_requirements as MR

OLD = "95aaf280-32c4-4fdb-9861-3bd12b97424c"
SPAN = 2.5
#: the bodies exactly as sent (sent[0].body of each case's measure.json)
BODIES = {
    "c1": '{"flags":[],"comment":"make the mesh a bit finer overall","mode":"rebuild"}',
    "c2": ('{"flags":[{"x":0.0028641970711760223,"y":-0.0015310495897817116,"z":0.0309833325445652,'
           '"span":0.032153903091734715,"patch":"Face_9","normal":[0,0,0.9999999999999999],'
           '"note":"make it finer here"}],"comment":"","mode":"rebuild"}'),
    "c3": ('{"flags":[{"x":-0.05600833147764206,"y":-0.0318417896827062,"z":0.017114439358313877,'
           '"span":0.1828975498948418,"patch":"Face_2","normal":[-1,0,0],"ask":"coarser",'
           '"faces":[{"id":"Face_2","label":"Face 2 \\u00b7 flat 143 \\u00d7 31 mm"}]}],"comment":"","mode":"rebuild"}'),
    "c4": ('{"flags":[{"x":0.05600833147764206,"y":-0.03601132581631342,"z":0.01554313643525044,'
           '"span":0.018756443470178588,"patch":"Face_7","normal":[1,0,0],"note":"better quality here"}],'
           '"comment":"","mode":"rebuild"}'),
}
#: the faces each mark tied on the upload's own face map (the lab's resolve_marks on the STEP; the real jobs' rows)
TIED = {"c2": ["Face_9"], "c3": ["Face_2"], "c4": ["Face_7", "Face_11"]}


def _blank(**kw):
    d = {"stated_unit": "none", "sizes": [], "counts": [], "layers": [], "local": [], "physics": [],
         "element_kind": [], "limits": [], "other": [], "controls": [], "strictness": [],
         "applies_to": {"whole": [], "lines": []}}
    d.update(kw)
    return d


#: the notes reader's readings that reproduce the real jobs' words exactly (old code, lab replay)
READ = {
    "c1": _blank(strictness=[{"target": "all", "strictness": "flexible", "quote": "a bit"}]),
    "c2": _blank(local=[{"where": "here", "what": "finer", "value": 0, "unit": "none", "quote": "make it finer here"}]),
    "c3": _blank(local=[{"where": "here", "what": "coarser", "value": 0, "unit": "none",
                         "quote": "coarser, about twice the size it had here"}]),
    "c4": _blank(local=[{"where": "here", "what": "finer", "value": 0, "unit": "none", "quote": "better quality here"}]),
}


def _notes(case):
    din = DisputeIn.model_validate(json.loads(BODIES[case]))
    flags = [f.model_dump(exclude_none=True) for f in din.flags]
    assert CR.asks_change(flags, din.comment)
    marks = [CR.MarkFaces(i + 1, tuple({"id": f, "label": f, "sig": None} for f in TIED[case]),
                          CR.radius_of(fl, span_factor=SPAN)) for i, fl in enumerate(flags)]
    return CR.request_notes(flags, marks, din.comment, CR.faces_of(marks), of_job_id=OLD, span_factor=SPAN)


def _read(case):
    """What the requirements step makes of the reading (mesh_requirements.decide's `answered`, the FEA route)."""
    from meshpipeline.contracts.user_notes import clean, own_notes
    notes = own_notes(clean(_notes(case)))
    req, _dropped, not_applied = MR.check(json.dumps(READ[case]), MR.notes_text({"user_notes": notes}), "fea")
    req = MR.bind_picks(req, notes)
    not_applied = MR.whole_change(req, not_applied, notes)
    return req, not_applied, notes


def test_every_real_body_is_a_change_with_one_note_per_ask():
    kinds = {c: [((n.get("mark") or {}).get("ask") or {}).get("kind") for n in _notes(c)] for c in BODIES}
    assert kinds == {"c1": [None], "c2": ["finer"], "c3": ["coarser"], "c4": ["quality"]}


def test_c1_finer_overall_steps_every_size_and_never_says_no_limit():
    req, _na, _notes_ = _read("c1")
    assert req[MR.WHOLE_CHANGE]["scale"] == 0.75                      # "a bit": three quarters
    assert not MR.strictness_unnamed(MR.section("used", requirements=req))
    # the parts reader's halving of Part_1 from the same words is dropped: the whole change steps every size
    scaled = {"Part_1": {"scale": 0.5, "quote": "make the mesh a bit finer overall", "rest": False}}
    assert PS.without_whole_change(scaled, req) == {}
    # an area asked from other words stays
    other = {"Feature_1": {"scale": 0.5, "quote": "finer at the holes", "faces": ["Face_11"]}}
    assert PS.without_whole_change(other, req) == other


def test_c2_finer_at_the_spot_still_sizes_the_spot():
    req, _na, _n = _read("c2")
    (e,) = req["local"]
    assert (e["what"], e["mark"], e["faces"]) == ("finer", 1, ["Face_9"]) and e.get("spot_m")
    assert not req.get(MR.MARK_UNSIZED)


def test_c3_coarser_button_on_a_picked_face():
    req, _na, _n = _read("c3")
    (e,) = req["local"]
    assert (e["what"], e["mark"], e["faces"], e.get("factor")) == ("coarser", 1, ["Face_2"], 2.0)
    assert not e.get("spot_m")                                          # a picked face is the face


def test_c3_a_reading_that_says_finer_for_the_coarser_button_is_overruled():
    bad = _blank(local=[{"where": "here", "what": "finer", "value": 0, "unit": "none",
                         "quote": "coarser, about twice the size it had here"}])
    from meshpipeline.contracts.user_notes import clean, own_notes
    notes = own_notes(clean(_notes("c3")))
    req, _d, _na = MR.check(json.dumps(bad), MR.notes_text({"user_notes": notes}), "fea")
    (e,) = MR.bind_picks(req, notes)["local"]
    assert e["what"] == "coarser"


def test_c4_better_quality_is_no_size_anywhere():
    req, _na, notes = _read("c4")
    assert req["local"] == []                                           # nothing sized at the mark
    assert not any(r.get("field") == "local" for r in req["rows"])
    assert [(e["mark"], e["kind"]) for e in req[MR.MARK_UNSIZED]] == [(1, "quality")]
    (line,) = MR.unsized_words(req)
    assert "better element shapes" in line and "no element size was set" in line and "anywhere else" not in line
    # nor may the parts reader size a part from those words
    ps = {"status": "used", "entries": [{"parts": ["Part_1"], "ask": "refine", "quote": "better quality here"},
                                        {"parts": ["Part_2"], "ask": "size", "quote": "3 mm on the bracket"}]}
    assert [e["quote"] for e in PS.without_unsized_marks(ps, notes)["entries"]] == ["3 mm on the bracket"]


def test_c4_a_size_read_for_the_whole_mesh_from_a_quality_mark_is_dropped():
    bad = _blank(sizes=[{"what": "global", "value": 9.2, "unit": "mm", "quote": "better quality here"}])
    from meshpipeline.contracts.user_notes import clean, own_notes
    notes = own_notes(clean(_notes("c4")))
    req, _d, _na = MR.check(json.dumps(bad), MR.notes_text({"user_notes": notes}), "fea")
    if req["sizes"]["global_mm"] is None:
        return                                                          # the check itself refused it (no number there)
    req = MR.bind_picks(req, notes)
    assert req["sizes"]["global_mm"] is None and req["local"] == []


def test_a_change_is_said_only_as_measured():
    # c3 as it really was: Face 2 measured 10.5 mm before and after - "not changed", never "18 -> 37"
    said = MM.change_words("at the face you picked (Face 2)", "coarser", 10.48, 10.48,
                           why="the plan set about 37 mm there, but the mesher kept the size it had")
    assert said.startswith("You asked for coarser elements at the face you picked (Face 2): not changed")
    assert "10 mm now" in said and "18" not in said
    # c2 as it really was: 4.2 -> 2.1 mm at the spot - changed
    assert MM.judge(4.2, 2.1, "finer") == "changed"
    assert "the last mesh had about 4.2 mm there; this one has about 2.1 mm" in MM.change_words(
        "at the spot you marked", "finer", 4.2, 2.1)
    # under the threshold, or the wrong way, is never "changed"
    assert MM.judge(10.0, 9.0, "finer") == "not_changed"
    assert MM.judge(10.0, 11.6, "coarser") == "changed" and MM.judge(10.0, 11.4, "coarser") == "not_changed"
    assert MM.judge(1.9, 9.2, "finer") == "other_way"
    # a size not measured on either mesh is never said as a change
    assert "not confirmed" in MM.change_words("at the spot you marked", "finer", None, 2.1)


def test_a_mark_row_not_changed_is_not_done():
    plan = {"requirements": MR.section("used", requirements={
        "local": [{"id": "mark_1", "what": "coarser", "mark": 1, "faces": ["Face_2"], "change_of": OLD}], "rows": []}),
        "finer": [{"id": "Pick_1", "faces": ["Face_2"], "target_mm": 36.85, "change": True, "coarser": True}]}
    rows = [{"ordinal": 1, "kind": "coarser", "status": "partly", "said": "x",
             "measured": [{"what": "element size at the mark", "before": None, "after": 9.09, "unit": "mm"}]}]
    sizes = {"prev": 9.33, "now": 9.33}
    orig = MM.size_at
    MM.size_at = lambda where, faces, spot=None: sizes[where]
    try:
        (row,) = MM.mark_rows("now", rows, plan, "prev")
    finally:
        MM.size_at = orig
    assert row["status"] == "not_done" and row["measured"][0]["before"] == 9.33
    assert row["said"] == "The face you picked kept its size: about 9.3 mm before, about 9.3 mm now."
    assert row["why"] == "The plan set about 37 mm there, but the mesher kept the size it had."


def test_a_face_held_by_its_own_hole_says_so_in_plain_words():
    """VER-mark22: when a face asked coarser stays, the reason names the feature ON the face that holds it."""
    plan = {"zones": [{"id": "H3", "kind": "hole", "faces": ["Face_2", "Face_11"], "size_m": 0.0019},
                      {"id": "W1", "kind": "wall", "faces": ["Face_1"], "size_m": 0.0095}],
            "finer": [{"id": "Pick_1", "faces": ["Face_2"], "target_mm": 18.7, "change": True, "coarser": True}]}
    why = MM.held_by(plan, ["Face_2"], 9.3)
    assert why.startswith("a hole on this face keeps its own finer size (about 1.9 mm)")
    assert "H3" not in why and "Face" not in why
    assert MM.held_by({"zones": plan["zones"][1:], "finer": plan["finer"]}, ["Face_2"], 9.3).startswith(
        "the plan set about 19 mm there")


def test_notes_with_a_mark_are_known_so_the_models_own_sentence_is_left_out():
    """VER-mark21: with real c4's plan decision the model wrote "Applied the request for better quality on the
    selected flat and round faces" while the measured quality row was not done; a run whose notes carry a mark says
    what was done there only through the marks' measured rows."""
    from meshpipeline.engines import fea_driver as FD
    assert FD.marked_notes({"user_notes": [{"text": "better quality here", "mark": {"ordinal": 1}}]})
    assert not FD.marked_notes({"user_notes": [{"text": "make the mesh a bit finer overall"}]})
    assert not FD.marked_notes(None)
