"""VER-mark1..mark4: each mark's own ask, read from its button and its words; one note per mark; a mark's words kept to
the mark by the requirements reading."""
from __future__ import annotations

import json

import pytest

from meshpipeline.application import change_request as CR
from meshpipeline.application import mark_asks as MA
from meshpipeline.contracts import user_notes as UN
from meshpipeline.engines import mesh_requirements as MR


@pytest.mark.parametrize("words,button,size,kind,extra", [
    ("make it finer here", "", None, "finer", {"factor": 0.5}),
    ("a lot finer", "", None, "finer", {"factor": pytest.approx(1 / 3)}),
    ("a bit finer please", "", None, "finer", {"factor": 0.75}),
    ("make it coarser here", "", None, "coarser", {"factor": 2.0}),
    ("", "finer", None, "finer", {"factor": 0.5}),
    ("", "finer", 2.5, "size", {"size_mm": 2.5}),
    ("3 mm here", "", None, "size", {"size_mm": 3.0}),
    ("0.2 in here", "", None, "size", {"size_mm": pytest.approx(5.08)}),
    ("coarser", "finer", None, "coarser", {}),                  # the words beat the button
    ("fix the skewness here", "", None, "quality", {"metric": "skewness"}),
    ("bad jacobian", "", None, "quality", {"metric": "jacobian"}),
    # VER-any7: clumped cells are evened out with the cells round them (the size measured there), not only reshaped
    ("these cells look clumped, spread them out", "", None, "even", {}),
    ("use 8 layers here", "", None, "layers", {"layers": 8}),
    ("add 3 more layers", "", None, "layers", {"layers_more": 3}),
    ("make the first layer thinner here", "", None, "layers", {"first_factor": 0.5}),
    ("first layer 0.05 mm here", "", None, "layers", {"first_mm": 0.05}),
    ("this looks bad", "", None, "look", {}),
    ("", "look", None, "look", {}),
])
def test_each_ask_is_read_from_the_button_and_the_words(words, button, size, kind, extra):
    a = MA.read(words, button, size)
    assert a is not None and a.kind == kind
    for k, v in extra.items():
        assert getattr(a, k) == v


def test_words_for_the_whole_mesh_are_no_mark_ask():
    assert MA.read("make the mesh a bit finer overall") is None
    assert MA.read("") is None


def test_a_mark_with_no_words_takes_the_shared_words_and_a_bare_mark_asks_for_a_look():
    flags = [{"x": 0, "y": 0, "z": 0, "note": "coarser here"}, {"x": 1, "y": 0, "z": 0},
             {"x": 2, "y": 0, "z": 0, "ask": "finer"}]
    asks = MA.for_flags(flags, "make it finer")
    assert [a.kind for a in asks] == ["coarser", "finer", "finer"]
    assert MA.uses_shared(flags)
    assert MA.for_flags([{"x": 0, "y": 0, "z": 0}], "")[0].kind == "look"


def test_coarser_never_comes_back_finer():
    a = MA.read("make it coarser here", "finer")
    assert a.kind == "coarser" and a.factor > 1


def _face(fid):
    return {"id": fid, "label": f"Face {fid[-1]}", "sig": {"area_m2": 1e-4, "centroid_m": [0, 0, 0]}}


def _two_marks():
    flags = [{"x": 0.0, "y": 0.0, "z": 0.0, "span": 0.01, "note": "finer here", "normal": [0, 0, 1]},
             {"x": 0.1, "y": 0.0, "z": 0.0, "span": 0.01, "note": "coarser here"}]
    marks = [CR.MarkFaces(1, (_face("Face_1"),), 0.004), CR.MarkFaces(2, (_face("Face_2"),), 0.004)]
    return flags, marks


def test_two_marks_are_two_notes_each_with_its_own_faces_and_ask():
    flags, marks = _two_marks()
    notes = CR.mark_notes(flags, marks, MA.for_flags(flags, ""), of_job_id="job-1", span_factor=2.5)
    assert [n["text"] for n in notes] == ["finer here", "coarser here"]
    assert [[f["id"] for f in n["faces"]] for n in notes] == [["Face_1"], ["Face_2"]]
    assert [UN.mark_of(n)["ask"]["kind"] for n in notes] == ["finer", "coarser"]
    assert UN.mark_of(notes[0])["normal"] == [0.0, 0.0, 1.0]
    # kept through the notes' own contract, and never merged as one
    kept = UN.merge([], [*notes, *notes])
    assert len(UN.clean(kept)) == 2 and all(UN.mark_of(n) for n in UN.clean(kept))


def test_a_button_alone_makes_a_note_in_plain_words():
    flags = [{"x": 0.0, "y": 0.0, "z": 0.0, "ask": "finer"}]
    notes = CR.mark_notes(flags, [CR.MarkFaces(1, (_face("Face_1"),), 0.0)], MA.for_flags(flags, ""),
                          of_job_id="j", span_factor=2.5)
    assert notes[0]["text"].startswith("finer") and UN.mark_of(notes[0])["ask"]["source"] == "button"


def _reading(**over):
    raw = {"stated_unit": "none", "sizes": [], "counts": [], "layers": [], "local": [], "physics": [],
           "element_kind": [], "limits": [], "other": [], "controls": [], "strictness": [],
           "applies_to": {"whole": [], "lines": []}}
    raw.update(over)
    return json.dumps(raw)


def test_each_marks_place_entry_gets_its_own_faces():
    flags, marks = _two_marks()
    notes = CR.mark_notes(flags, marks, MA.for_flags(flags, ""), of_job_id="j", span_factor=2.5)
    text = "\n".join(n["text"] for n in notes)
    req, _d, _n = MR.check(_reading(local=[
        {"where": "here", "what": "finer", "value": 0, "unit": "none", "quote": "finer here"},
        {"where": "here", "what": "coarser", "value": 0, "unit": "none", "quote": "coarser here"}]), text, "flow")
    req = MR.bind_picks(req, notes, cells=True)
    by = {e["what"]: e for e in req["local"]}
    assert by["finer"]["faces"] == ["Face_1"] and by["coarser"]["faces"] == ["Face_2"]
    assert by["finer"]["mark"] == 1 and by["coarser"]["mark"] == 2


def test_a_marks_ask_stands_when_the_reading_missed_it():
    flags, marks = _two_marks()
    notes = CR.mark_notes(flags, marks, MA.for_flags(flags, ""), of_job_id="j", span_factor=2.5)
    req, _d, _n = MR.check(_reading(), "\n".join(n["text"] for n in notes), "flow")
    req = MR.bind_picks(req, notes, cells=True)
    kinds = sorted((e["what"], e["mark"], tuple(e.get("faces") or ())) for e in req["local"])
    assert kinds == [("coarser", 2, ("Face_2",)), ("finer", 1, ("Face_1",))]


def test_layers_typed_at_a_mark_are_the_marks_not_the_whole_mesh():
    flags = [{"x": 0.0, "y": 0.0, "z": 0.0, "note": "use 8 layers here"}]
    notes = CR.mark_notes(flags, [CR.MarkFaces(1, (_face("Face_3"),), 0.0)], MA.for_flags(flags, ""),
                          of_job_id="j", span_factor=2.5)
    req, _d, _n = MR.check(_reading(layers=[{"what": "count", "value": 8, "unit": "none",
                                             "quote": "use 8 layers here"}]), notes[0]["text"], "flow")
    assert req["layers"]["count"] == 8
    req = MR.bind_picks(req, notes, cells=True)
    assert req["layers"]["count"] is None
    assert req[MR.MARK_LOCAL][0]["value"] == 8 and req[MR.MARK_LOCAL][0]["faces"] == ["Face_3"]


def test_a_limit_typed_at_a_mark_stays_one_the_solid_quality_pass_aims_at():
    flags = [{"x": 0.0, "y": 0.0, "z": 0.0, "note": "aspect ratio under 5 here"}]
    notes = CR.mark_notes(flags, [CR.MarkFaces(1, (_face("Face_3"),), 0.0)], MA.for_flags(flags, ""),
                          of_job_id="j", span_factor=2.5)
    raw = _reading(limits=[{"measure": "aspect_ratio", "shape": "any", "direction": "max", "target": 5,
                            "allowed_percent": 0, "outer": 0, "has_outer": False,
                            "quote": "aspect ratio under 5 here"}])
    solid, _d, _n = MR.check(raw, notes[0]["text"], "solid")
    n_before = len(solid.get("limits") or [])
    solid = MR.bind_picks(solid, notes, cells=False)
    assert len(solid.get("limits") or []) == n_before and not solid.get(MR.MARK_LOCAL)
    flow, _d, _n = MR.check(raw, notes[0]["text"], "flow")
    flow = MR.bind_picks(flow, notes, cells=True)
    assert flow[MR.MARK_LOCAL] and not [x for x in flow.get("limits") or [] if "aspect" in str(x.get("measure"))]


def test_the_change_run_starts_on_the_engine_that_delivered():
    from types import SimpleNamespace

    from meshpipeline.engines.registry import engine_names
    eng = next(iter(sorted(engine_names())))
    parent = SimpleNamespace(final_result={"engine": eng}, mesh_engine="")
    assert CR.delivered_engine(parent) == eng
    assert CR.delivered_engine(SimpleNamespace(final_result=None, mesh_engine="nope")) == ""
