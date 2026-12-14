"""VER-mark36: A MARK'S ASK IS TIED BY ITS NUMBER, NEVER BY ITS WORDS (dev, 14 Dec, a 14-part bonded assembly).

Four faces marked on a delivered mesh: marks 1 and 4 two flat faces "Coarser" (the same words, factor 2), marks 2 and 3
two round hole faces "Finer" (the same words, factor 0.5). The words matched mark 1 (and mark 2) first, so every ask
landed on marks 1 and 2's faces - three times each - the result's dedupe dropped marks 3 and 4's rows, and their rows
then read "done" from any line naming their face. Small made-up faces; no customer file.
"""
from __future__ import annotations

import json

from meshpipeline.api.schemas.job import DisputeIn
from meshpipeline.application import change_request as CR
from meshpipeline.application import mark_results as MRS
from meshpipeline.engines import mark_measure as MM
from meshpipeline.engines import mesh_requirements as MR

OLD = "0e2a7c55-0000-4000-8000-000000000001"
COARSER = "coarser, about twice the size it had here"
FINER = "finer, about half the size it had here"
#: mark ordinal -> (button, face picked)
MARKS = {1: ("coarser", "Part_1_Face_3"), 2: ("finer", "Part_2_Face_5"), 3: ("finer", "Part_3_Face_5"),
         4: ("coarser", "Part_4_Face_3")}


def _flag(ask: str, face: str) -> dict:
    return {"x": 0.0, "y": 0.0, "z": 0.0, "span": 0.02, "patch": face, "normal": [0, 0, 1], "ask": ask,
            "faces": [{"id": face, "label": face}]}


def _notes() -> list[dict]:
    from meshpipeline.contracts.user_notes import clean, own_notes
    din = DisputeIn.model_validate({"flags": [_flag(*MARKS[k]) for k in sorted(MARKS)], "comment": "",
                                    "mode": "rebuild"})
    flags = [f.model_dump(exclude_none=True) for f in din.flags]
    marks = [CR.MarkFaces(k, ({"id": MARKS[k][1], "label": MARKS[k][1], "sig": None},),
                          CR.radius_of(flags[k - 1], span_factor=2.5)) for k in sorted(MARKS)]
    return own_notes(clean(CR.request_notes(flags, marks, "", CR.faces_of(marks), of_job_id=OLD, span_factor=2.5)))


def _blank(**kw) -> dict:
    d = {"stated_unit": "none", "sizes": [], "counts": [], "layers": [], "local": [], "physics": [],
         "element_kind": [], "limits": [], "other": [], "controls": [], "strictness": [],
         "applies_to": {"whole": [], "lines": []}}
    d.update(kw)
    return d


def _entry(what: str, quote: str) -> dict:
    return {"where": "here", "what": what, "value": 0, "unit": "none", "quote": quote}


def _read(local: list[dict]) -> dict:
    notes = _notes()
    req, _dropped, _na = MR.check(json.dumps(_blank(local=local)), MR.notes_text({"user_notes": notes}), "fea")
    return MR.bind_picks(req, notes)


def _by_mark(req: dict) -> list[tuple]:
    return sorted((e.get("mark"), tuple(e.get("faces") or ()), e.get("what"), e.get("factor"))
                  for e in req["local"])


WANT = [(1, ("Part_1_Face_3",), "coarser", 2.0), (2, ("Part_2_Face_5",), "finer", 0.5),
        (3, ("Part_3_Face_5",), "finer", 0.5), (4, ("Part_4_Face_3",), "coarser", 2.0)]


def test_the_notes_are_two_pairs_of_marks_with_the_same_words():
    notes = _notes()
    assert [(n["mark"]["ordinal"], n["text"]) for n in notes] == [(1, COARSER), (2, FINER), (3, FINER), (4, COARSER)]


def test_two_marks_with_the_same_words_each_keep_their_own_faces():
    # the reader read one entry per mark, as the real job's did
    req = _read([_entry("coarser", COARSER), _entry("finer", FINER), _entry("finer", FINER),
                 _entry("coarser", COARSER)])
    assert _by_mark(req) == WANT
    # every entry carries the run the change was asked on
    assert {e.get("change_of") for e in req["local"]} == {OLD}


def test_the_finer_and_coarser_lines_are_said_once_per_mark():
    req = _read([_entry("coarser", COARSER), _entry("finer", FINER), _entry("finer", FINER),
                 _entry("coarser", COARSER)])
    rows = [r for r in req["rows"] if r.get("field") == "local"]
    assert sorted(int(r["mark"]) for r in rows) == [1, 2, 3, 4]
    asked = [str(r.get("asked") or "").lower() for r in rows]
    assert sum("coarser" in a for a in asked) == 2 and sum("finer" in a for a in asked) == 2


def test_more_readings_of_the_same_words_are_folded_into_each_marks_one_entry():
    req = _read([_entry("coarser", COARSER)] * 3 + [_entry("finer", FINER)] * 3)
    assert _by_mark(req) == WANT
    assert sorted(int(r["mark"]) for r in req["rows"] if r.get("field") == "local") == [1, 2, 3, 4]


def test_one_reading_for_words_two_marks_share_still_gives_each_mark_its_own_ask():
    req = _read([_entry("coarser", COARSER), _entry("finer", FINER)])
    assert _by_mark(req) == WANT


def test_binding_again_changes_nothing():
    req = _read([_entry("coarser", COARSER), _entry("finer", FINER), _entry("finer", FINER),
                 _entry("coarser", COARSER)])
    again = MR.bind_picks(json.loads(json.dumps(req)), _notes())
    assert _by_mark(again) == WANT


def test_a_size_typed_at_a_mark_is_that_marks_size():
    from meshpipeline.contracts.user_notes import clean, own_notes
    din = DisputeIn.model_validate({"flags": [{**_flag("finer", "Part_1_Face_3"), "ask": None,
                                               "note": "2 mm here"},
                                              {**_flag("finer", "Part_2_Face_5"), "ask": None,
                                               "note": "2 mm here"}], "comment": "", "mode": "rebuild"})
    flags = [f.model_dump(exclude_none=True) for f in din.flags]
    marks = [CR.MarkFaces(i + 1, ({"id": f["faces"][0]["id"], "label": f["faces"][0]["id"], "sig": None},),
                          CR.radius_of(f, span_factor=2.5)) for i, f in enumerate(flags)]
    notes = own_notes(clean(CR.request_notes(flags, marks, "", CR.faces_of(marks), of_job_id=OLD, span_factor=2.5)))
    read = _blank(local=[{"where": "here", "what": "size", "value": 2, "unit": "mm", "quote": "2 mm here"}])
    req, _d, _na = MR.check(json.dumps(read), MR.notes_text({"user_notes": notes}), "fea")
    req = MR.bind_picks(req, notes)
    got = sorted((e["mark"], tuple(e["faces"]), e["mm"]) for e in req["local"])
    assert got == [(1, ("Part_1_Face_3",), 2.0), (2, ("Part_2_Face_5",), 2.0)]


def test_the_report_keeps_one_row_per_mark():
    row = {"asked": "Coarser elements at the face you picked", "delivered": "about 9.3 mm", "met": None,
           "field": "local"}
    rows = [{**row, "mark": k} for k in (1, 4)] + [{**row, "mark": 1}]
    rep = MR.finish_report(rows, 1000, "")
    assert sorted(r["mark"] for r in rep["rows"]) == [1, 4]


# --------------------------------------------------------------------------------- the marks' rows ----
def _state(tmp_path) -> dict:
    return {"user_notes": _notes(), "openfoam_workspace": str(tmp_path)}


def test_a_mark_with_no_measured_change_is_never_done(tmp_path):
    from meshpipeline.engines.mark_rework import add_results
    add_results(tmp_path, [
        # measured on both meshes, the way asked: done
        {"ordinal": 1, "kind": "coarser", "status": "done", "said": "The face you picked went from 9.3 to 19 mm.",
         "measured": [{"what": "element size at the mark", "before": 9.3, "after": 19.0, "unit": "mm"}]},
        # built at the size aimed at, but the size it had before was not measured: not confirmed
        {"ordinal": 2, "kind": "size", "status": "done", "said": "elements at the mark are about 1 mm",
         "measured": [{"what": "element size at the mark", "before": None, "after": 1.0, "unit": "mm"}]}])
    lines = ["You asked for finer elements at Part_3_Face_5: elements there are about 1 mm; the size the last mesh "
             "had there could not be measured, so the change is not confirmed."]
    got = {r["ordinal"]: r for r in MRS.rows(_state(tmp_path), remarks=lines)}
    assert got[1]["status"] == "done"
    assert got[2]["status"] == "partly" and "not confirmed" in got[2]["why_not"]
    # no row of its own: a line naming its face is no measure
    assert got[3]["status"] == "partly" and got[3]["status"] != "done"
    assert got[4]["status"] == "not_done"


def test_a_line_is_done_only_when_it_says_a_measured_change_the_way_asked(tmp_path):
    lines = ["You asked for finer elements at Part_2_Face_5: the last mesh had about 4 mm there; this one has about "
             "2 mm.",
             "You asked for finer elements at Part_3_Face_5: not changed - about 4 mm now, about 4 mm in the last mesh.",
             "You asked for coarser elements at Part_4_Face_3: the last mesh had about 9 mm there; this one has about "
             "4.5 mm."]
    got = {r["ordinal"]: r for r in MRS.rows(_state(tmp_path), remarks=lines)}
    assert got[2]["status"] == "done" and got[2]["measured"][0]["before"] == 4.0
    assert got[3]["status"] == "not_done"
    assert got[4]["status"] != "done"                    # the numbers went the other way


def test_a_line_on_a_face_two_marks_share_is_no_marks_line(tmp_path):
    notes = _notes()
    for n in notes:
        n["faces"] = [{"id": "Part_1_Face_3", "label": "Part_1_Face_3", "sig": None}]
    lines = ["You asked for coarser elements at Part_1_Face_3: the last mesh had about 9 mm there; this one has "
             "about 19 mm."]
    got = MRS.rows({"user_notes": notes, "openfoam_workspace": str(tmp_path)}, remarks=lines)
    assert [r["status"] for r in got] == ["not_done"] * 4


def test_a_change_well_short_of_the_step_asked_is_said_so():
    plan = {"requirements": MR.section("used", requirements={
        "local": [{"id": "m1", "what": "coarser", "mark": 1, "faces": ["Part_1_Face_3"], "factor": 2.0,
                   "change_of": OLD},
                  {"id": "m2", "what": "finer", "mark": 2, "faces": ["Part_2_Face_5"], "factor": 0.5,
                   "change_of": OLD}], "rows": []})}
    rows = [{"ordinal": 1, "kind": "coarser", "status": "partly", "said": "x",
             "measured": [{"what": "element size at the mark", "before": None, "after": 11.0, "unit": "mm"}]},
            {"ordinal": 2, "kind": "size", "status": "partly", "said": "x",
             "measured": [{"what": "element size at the mark", "before": None, "after": 2.0, "unit": "mm"}]}]
    sizes = {("prev", "Part_1_Face_3"): 9.0, ("now", "Part_1_Face_3"): 11.0,     # 1.22 times: short of twice
             ("prev", "Part_2_Face_5"): 4.0, ("now", "Part_2_Face_5"): 2.0}      # half: as asked
    orig = MM.size_at
    MM.size_at = lambda where, faces, spot=None: sizes[(where, list(faces)[0])]
    try:
        one, two = MM.mark_rows("now", rows, plan, "prev")
    finally:
        MM.size_at = orig
    assert one["status"] == "partly" and "short of the 2 times you asked for" in one["said"]
    assert two["status"] == "done" and "short" not in two["said"]
    assert MM.short_of(10.0, 13.5, "coarser", 2.0) == "" and MM.short_of(10.0, 12.5, "coarser", 2.0)
    assert MM.short_of(10.0, 8.0, "finer", 0.5) and MM.short_of(10.0, 7.5, "finer", 0.5) == ""
    assert MM.short_of(None, 8.0, "finer", 0.5) == "" and MM.short_of(10.0, 12.0, "coarser", None) == ""
