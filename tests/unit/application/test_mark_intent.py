# Responsibility: Verify VER-any6..VER-any8 - a mark's words are read for what they mean by the model (its asks checked
# against what the route can make, what it understood kept), the word rules stand when the model fails; "even" becomes
# the size measured round the mark, "smooth" better shapes where a route has no smoothing tool; the row says what was
# understood, and words that map to nothing say so with what can be said instead.
# Boundaries: pure - the model is stood in for (fake ask_fn), the delivered mesh's measure is stood in for.
from __future__ import annotations

import asyncio
import json

import pytest

from meshpipeline.application import change_spec as CS
from meshpipeline.application import mark_asks as MA
from meshpipeline.application import mark_intent as MI

EVEN = "this spot has really clumped up and bad cells, make it even with the cells around it"
SMOOTH = "make the mesh smoother here"
METRICS = "fix the quality metrics here"


def _mark_note(words, ordinal, *, job="job-1", picked=False):
    a = MA.read(words)
    return {"id": f"c{ordinal}", "text": words, "source": "change", "change_of": job,
            "faces": [{"id": "Face_12", "label": "Face 12 · round Ø14.3 mm"}],
            "mark": {"ordinal": ordinal, "center_m": [0.02, 0.04, 0.01], "radius_m": 0.003, "picked": picked,
                     "ask": a.as_dict()}}


def _notes():
    return [{"id": "n0", "text": "static stress", "source": "intake"},
            _mark_note(EVEN, 1), _mark_note(SMOOTH, 2), _mark_note(METRICS, 3)]


def _model(answer):
    calls = []

    async def ask(messages):
        calls.append(messages)
        return answer if isinstance(answer, str) else json.dumps(answer)
    ask.calls = calls
    return ask


ANSWER = {"marks": [
    {"mark": 1, "asks": [{"kind": "even"}], "understood": "Even out the clumped cells here with those around them."},
    {"mark": 2, "asks": [{"kind": "smooth"}], "understood": "A gentler change of size here."},
    {"mark": 3, "asks": [{"kind": "quality", "metric": ""}], "understood": "Better element shapes here."},
]}


# #
# the word rules: the fast path and the fallback
# #

@pytest.mark.parametrize(("words", "kind"), [
    (EVEN, "even"), ("make it even with the cells around it", "even"), ("it's clumped up here", "even"),
    ("too dense here, match the rest", "even"), (SMOOTH, "smooth"), ("the size jumps here", "smooth"),
    (METRICS, "quality"), ("bad cells here", "quality"), ("clean this up", "quality"),
    ("better quality here", "quality"), ("this looks wrong", "look"), ("finer here", "finer"),
])
def test_the_rules_read_the_conversational_phrases(words, kind):
    a = MA.read(words)
    assert a is not None and a.kind == kind
    assert MA.plain(a)


def test_cell_words_are_the_marks_own_never_a_model_setting():
    # the intake's fixed rules read "fix" as a fixed support: words about the cells never reach them
    assert not CS.asks_more_than_sizes(METRICS) and not CS.asks_more_than_sizes(EVEN)
    assert CS.asks_more_than_sizes("fix the cells here and make this part a shell")
    assert CS.words_of(_notes()) == ("job-1", [])            # only cell words: the marks' reader alone reads them
    assert [it["mark"] for it in MI.items_of(_notes())] == [1, 2, 3]


# #
# VER-any6: the model reads what they mean, on every route
# #

@pytest.mark.parametrize("route", ["solid", "shell", "flow"])
def test_the_models_asks_are_folded_into_each_mark(route):
    ask = _model(ANSWER)
    got = asyncio.run(MI.read(_notes(), route=route, ask_fn=ask))
    assert got["by"] == "model" and not got["failed"] and len(ask.calls) == 1
    sent = ask.calls[0]
    assert "even" in sent[0]["content"] and ("layers" in sent[0]["content"]) == (route == "flow")
    marks = json.loads(sent[1]["content"])["marks"]
    assert [m["mark"] for m in marks] == [1, 2, 3] and "3 mm in radius" in marks[0]["where"]
    notes = MI.fold(_notes(), got["marks"])
    asks = {n["mark"]["ordinal"]: n["mark"]["ask"] for n in notes if n.get("mark")}
    assert [asks[k]["kind"] for k in (1, 2, 3)] == ["even", "smooth", "quality"]
    assert all(asks[k]["by"] == "model" for k in (1, 2, 3))
    assert asks[1]["understood"].startswith("Even out") and asks[1]["words"] == EVEN


def test_asks_the_route_cannot_make_are_dropped_and_numbers_checked():
    items = MI.items_of(_notes())
    answer = {"marks": [{"mark": 1, "asks": [{"kind": "layers", "layers": 5}, {"kind": "finer", "factor": 2}]},
                        {"mark": 2, "asks": [{"kind": "size", "size_mm": -3}, {"kind": "coarser", "factor": 0.5}]},
                        {"mark": 9, "asks": [{"kind": "finer"}]}]}
    got = MI.checked(answer, items, "solid")
    assert got["1"]["asks"] == [{"kind": "finer", "factor": 0.5}]          # no layers on a solid; finer < 1
    assert got["2"]["asks"] == [{"kind": "coarser", "factor": 2.0}]        # no negative size; coarser > 1
    assert "9" not in got                                                  # not a mark that was asked about
    assert MI.checked(answer, items, "flow")["1"]["asks"][0] == {"kind": "layers", "layers": 5}


def test_the_model_failing_leaves_the_word_rules():
    async def broken(messages):
        raise TimeoutError("slow")
    got = asyncio.run(MI.read(_notes(), route="solid", ask_fn=broken))
    assert got["by"] == "rules" and got["failed"] and got["marks"] == {}
    assert MI.fold(_notes(), got["marks"]) == _notes()
    assert asyncio.run(MI.read(_notes(), route="solid", ask_fn=_model("no json here")))["by"] == "rules"
    assert asyncio.run(MI.read(_notes(), route="solid", use_model=False))["by"] == "rules"


def test_a_button_mark_is_never_read_again():
    notes = _notes()
    notes[1]["mark"]["ask"] = {"kind": "finer", "source": "button"}
    assert [it["mark"] for it in MI.items_of(notes)] == [2, 3]
    assert MI.fold(notes, {"1": {"asks": [{"kind": "coarser", "factor": 2}]}})[1] == notes[1]


def test_words_mapped_to_nothing_say_so_with_what_to_say_instead():
    got = MI.checked({"marks": [{"mark": 1, "asks": [], "understood": "Paint this area red."}]},
                     MI.items_of(_notes()), "solid")
    notes = MI.fold(_notes(), got)
    ask = notes[1]["mark"]["ask"]
    assert ask["kind"] == "words" and ask["cannot"]
    row = MI.with_understood({"status": "done", "said": ""}, ask)
    assert row["status"] == "not_done" and MI.CANNOT in row["said"] and "paint this area red" in row["said"]
    assert row["try"] == MI.SAY_INSTEAD
    look = MI.fold(_notes(), {"1": {"asks": [], "look": True, "understood": "They doubt it."}})[1]["mark"]["ask"]
    assert look["kind"] == "look"


def test_the_marks_reading_is_kept_with_the_change_and_read_once(monkeypatch):
    from meshpipeline.application import model_spec as SPEC
    store: dict = {}
    monkeypatch.setattr(SPEC, "load", lambda sid: json.loads(json.dumps(store.get(sid, {}))))
    monkeypatch.setattr(SPEC, "save", lambda sid, rec: store.__setitem__(sid, json.loads(json.dumps(rec))))
    monkeypatch.setattr(SPEC, "_facts", lambda sid: {"bodies": [], "neighbours": []})
    spec_ask = _model({"rows": [], "question": ""})
    mark_ask = _model(ANSWER)
    kw = {"job_id": "run-2", "use_model": True, "ask_fn": spec_ask, "mark_route": "solid", "mark_ask_fn": mark_ask}
    first = CS.at_run_start("s1", _notes(), **kw)
    again = CS.at_run_start("s1", _notes(), **kw)
    assert len(mark_ask.calls) == 1 and first["marks"] == again["marks"] and first["marks"]["by"] == "model"
    assert first["edits"] == []


# #
# VER-any7 / VER-any8: what each route makes of "even" and "smooth"
# #

@pytest.mark.parametrize("route", ["solid", "shell", "flow"])
def test_even_becomes_the_size_round_the_mark_and_smooth_the_routes_tool(route, monkeypatch):
    from meshpipeline.engines import mark_measure as MM
    monkeypatch.setattr(MM, "previous_mesh", lambda ws, job: "prev")
    monkeypatch.setattr(MI, "size_around_mm", lambda prev, mark, faces=(): (2.1, 0.6))
    notes = MI.fold(_notes(), MI.checked(ANSWER, MI.items_of(_notes()), route))
    state = {"user_notes": notes}
    assert MI.resolve("ws", state, route=route) == (2 if route != "solid" else 1)
    asks = {n["mark"]["ordinal"]: n["mark"]["ask"] for n in state["user_notes"] if n.get("mark")}
    assert asks[1]["kind"] == "size" and asks[1]["size_mm"] == 2.1 and asks[1]["intent"] == "even"
    assert asks[1]["understood"]                                           # what was understood rides along
    assert asks[2]["kind"] == ("smooth" if route == "solid" else "quality")
    assert asks[3]["kind"] == "quality"
    row = MI.with_understood({"status": "done", "said": "Done there."}, asks[1])
    assert row["said"].startswith("Understood: even out") and "2.1 mm" in row["said"]
    if route != "solid":
        row = MI.with_understood({"status": "done", "said": "Evened out."}, asks[2])
        assert row["status"] == "partly" and MI.SMOOTH_NEXT_BEST in row["said"]


def test_even_where_the_size_already_matches_is_better_shapes(monkeypatch):
    from meshpipeline.engines import mark_measure as MM
    monkeypatch.setattr(MM, "previous_mesh", lambda ws, job: "prev")
    monkeypatch.setattr(MI, "size_around_mm", lambda prev, mark, faces=(): (2.1, 2.0))
    state = {"user_notes": _notes()}
    MI.resolve("ws", state, route="solid")
    ask = state["user_notes"][1]["mark"]["ask"]
    assert ask["kind"] == "quality" and ask["intent"] == "even"


def test_even_smooth_and_quality_are_made_on_the_delivered_solid_mesh_whatever_the_setting(monkeypatch):
    from meshpipeline.engines import fea_local_rework as FLR
    monkeypatch.delenv(FLR.SETTING, raising=False)
    asks = [MA.read(EVEN), MA.read(SMOOTH), MA.read(METRICS)]
    assert FLR.always_local(asks)
    assert FLR.will_be_local(purpose="structural", asks=asks, words=f"{EVEN} {SMOOTH}")
    assert not FLR.always_local([MA.read("finer here")])
    local = FLR.local_asks({"user_notes": _notes()})
    assert [a["kind"] for a in local] == ["even", "smooth", "quality"]


def test_the_quality_row_says_what_was_tried_when_nothing_better_was_made():
    from meshpipeline.engines import fea_local_rework as FLR

    class _RT:
        @staticmethod
        def _sj(mesh, rows):
            import numpy as np
            return np.array([0.34])
    row = {"ordinal": 1, "kind": "quality", "said": "better shapes were not made: x; tried: re-laid at the same size "
                                                    "with better shapes, at the size round it (2.1 mm), with smoother "
                                                    "sizes through it"}
    import numpy as np
    out = FLR._kept_row(_RT, None, {"kind": "quality"}, {"core": type("C", (), {"elements": {0}})()}, row)
    assert out["status"] == "not_done" and "0.34" in out["said"] and "Tried: re-laid at the same size" in out["said"]
    assert "at the size round it (2.1 mm)" in out["said"] and np is not None
