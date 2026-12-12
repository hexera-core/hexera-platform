# Responsibility: Verify VER-any1..VER-any5 - anything said on a delivered mesh starts a change (only a plain doubt is a
# second look); the change's words are read into the model spec by the intake's reader once per run (one owner per
# setting); a spec change re-meshes the whole part and promises nothing of the rest; each thing said gets its own line
# (done with its number, the next best and why, or not for this mesh and the way on); and "Elsewhere" says no change
# when only the asked place moved.
# Boundaries: pure - the reader's model is stood in for (fake ask_fn), the session record and workspace are tmp files.
from __future__ import annotations

import asyncio
import json

import pytest

from meshpipeline.application import change_request as CR
from meshpipeline.application import change_spec as CS
from meshpipeline.application import mark_asks as MA
from meshpipeline.contracts.user_notes import read_remarks

# #
# VER-any1: the gate
# #

@pytest.mark.parametrize("words", [
    "make the mesh hexahedral", "make this part a shell", "leave out the bolts", "modal analysis",
    "use second order elements", "make the mesh about 60,000 elements", "I think this should be a shell",
    "the mesh here looks off, make it hex", "what about hex?", "can you make this finer?", "Coarser here",
    "2 mm here", "finer on this face", "should this be a shell?",
])
def test_any_words_that_are_not_a_plain_doubt_start_a_change(words):
    assert CR.is_change(words)
    assert CR.asks_change([{"x": 0, "y": 0, "z": 0, "note": words}], "")


@pytest.mark.parametrize("words", [
    "is this ok?", "this looks wrong", "look again here", "this looks bad, look again", "hmm",
    "why is the mesh so coarse here?", "what is the element size here?", "this is bad", "",
    "gap here", "please check", "the wake looks wrong, take another look", "can you check this?",
])
def test_a_plain_doubt_or_question_is_a_second_look(words):
    assert not CR.is_change(words)
    a = MA.read(words) if words else None
    assert a is None or a.kind == "look"
    assert not CR.asks_change([{"x": 0, "y": 0, "z": 0, "note": words}], "")


@pytest.mark.parametrize(("words", "kind"), [
    ("Coarser here", "coarser"), ("finer on this face", "finer"), ("2 mm here", "size"),
    ("make the mesh hexahedral", "words"), ("make this part a shell", "words"), ("leave out the bolts", "words"),
])
def test_a_marks_words_keep_their_quick_kind_or_go_to_the_reader(words, kind):
    a = MA.read(words)
    assert a is not None and a.kind == kind
    if kind == "words":
        assert a.words == words and words[:20] in MA.plain(a)


def test_buttons_are_unchanged():
    assert not CR.asks_change([{"x": 0, "y": 0, "z": 0, "ask": "look"}], "")
    assert CR.asks_change([{"x": 0, "y": 0, "z": 0, "ask": "finer"}], "")


# #
# VER-any2: the reading
# #

def _body(pid, name, size, thin=2.0):
    return {"id": pid, "name": name, "size_mm": list(size), "thickness_mm": thin, "holes": []}


ONE = {"bodies": [_body("Part_1", "Bracket", (120, 80, 40), 6.0)], "neighbours": []}
SIX = {"bodies": [_body(f"Part_{i}", f"Plate_{i}", (200, 100, 2)) for i in range(1, 7)], "neighbours": []}


def _notes(*texts, job="job-1", faces=None, button=False):
    out = [{"id": "n0", "text": "Nastran deck", "source": "intake"}]
    for k, t in enumerate(texts):
        n = {"id": f"c{k}", "text": t, "source": "change", "change_of": job}
        if faces:
            n["faces"] = faces
        if button:
            n["mark"] = {"ordinal": 1, "ask": {"kind": "finer", "source": "button"}}
        out.append(n)
    return out


def _model(rows):
    calls = []

    async def ask(messages):
        calls.append(messages)
        return json.dumps({"rows": rows, "question": ""})
    ask.calls = calls
    return ask


def _row(quote, sets, *, kind="model", ids=(), status="applied"):
    return {"about": {"kind": kind, "ids": list(ids), "name": ""}, "point": quote, "weight": "stated",
            "quote": quote, "source": 0, "status": status, "why": "", "set": sets}


def test_words_of_this_change_only_and_never_a_buttons_words():
    notes = [*_notes("finer", job="old"), *_notes("make the mesh hexahedral", faces=[{"id": "Face_3"}])[1:]]
    job, items = CS.words_of(notes)
    assert job == "job-1" and items == [{"text": "make the mesh hexahedral", "faces": [{"id": "Face_3", "label": ""}]}]
    assert CS.words_of(_notes("Finer here", button=True)) == ("job-1", [])
    assert CS.words_of([{"text": "hex", "source": "intake"}]) == ("", [])


def test_hexahedral_is_read_into_the_spec():
    ask = _model([_row("make the mesh hexahedral", [{"path": "bodies.Part_1.treatment", "value": "solid_hex"}],
                       kind="part", ids=["Part_1"])])
    got = asyncio.run(CS.read(_notes("make the mesh hexahedral"), ONE, ask_fn=ask))
    assert got["edits"] == [{"path": "bodies.Part_1.treatment", "value": "solid_hex"}]
    assert got["rows"][0]["quote"] == "make the mesh hexahedral" and not got["failed"]


def test_one_owner_sizes_and_counts_stay_the_notes():
    ask = _model([_row("about 60,000 elements, 3 layers", [{"path": "options.global_size_mm", "value": 2.5},
                                                           {"path": "options.layers", "value": 3}]),
                  _row("1 mm on this face", [{"path": "faces.Part_1_Face_3.size_mm", "value": 1.0}], kind="face"),
                  _row("second order", [{"path": "bodies.Part_1.element_order", "value": 2}], kind="part",
                       ids=["Part_1"])])
    got = asyncio.run(CS.read(_notes("about 60,000 elements, 3 layers, 1 mm on this face, second order"), ONE,
                              ask_fn=ask))
    assert got["edits"] == [{"path": "bodies.Part_1.element_order", "value": 2}]


def test_a_size_for_one_body_of_several_is_the_specs():
    assert CS.kept_path("bodies.Part_2.size_mm", about="part", bodies=6)
    assert not CS.kept_path("bodies.Part_1.size_mm", about="part", bodies=1)
    assert not CS.kept_path("bodies.Part_2.size_mm", about="model", bodies=6)


def test_a_reader_that_fails_leaves_the_run_as_it_was_said():
    async def broken(messages):
        raise TimeoutError("slow")
    got = asyncio.run(CS.read(_notes("make the mesh hexahedral"), ONE, ask_fn=broken))
    assert got["edits"] == [] and got["failed"]


def test_read_once_per_job_a_retry_takes_the_reading_kept(monkeypatch):
    from meshpipeline.application import model_spec as SPEC
    from meshpipeline.application import shell_check
    store: dict = {}
    monkeypatch.setattr(SPEC, "load", lambda sid: json.loads(json.dumps(store.get(sid, {}))))
    monkeypatch.setattr(SPEC, "save", lambda sid, rec: store.__setitem__(sid, json.loads(json.dumps(rec))))
    monkeypatch.setattr(SPEC, "_facts", lambda sid: SIX)
    monkeypatch.setattr(shell_check, "confirmed_choice", lambda sid, notes=None: ("solid", ""))
    ask = _model([_row("make this part a shell", [{"path": "bodies.Part_3.treatment", "value": "shell"}],
                       kind="part", ids=["Part_3"])])
    notes = _notes("make this part a shell", faces=[{"id": "Part_3_Face_1", "label": "Face 1"}])
    first = CS.at_run_start("s1", notes, job_id="run-2", use_model=True, ask_fn=ask)
    again = CS.at_run_start("s1", notes, job_id="run-2", use_model=True, ask_fn=ask)
    assert len(ask.calls) == 1 and first["edits"] == again["edits"]
    edits = {e["path"]: e["value"] for e in store["s1"]["edits"]}
    # the body asked is a shell; every other body stays what it was made as (a solid)
    assert edits["bodies.Part_3.treatment"] == "shell"
    assert all(edits[f"bodies.Part_{i}.treatment"] == "solid" for i in (1, 2, 4, 5, 6))
    assert all(e[CS.EDIT_TAG] == "run-2" for e in store["s1"]["edits"])
    spec = SPEC.spec_of(store["s1"], SIX)
    from meshpipeline.contracts import model_spec as MS
    assert MS.treatments(spec)["Part_3"] == "shell" and MS.treatments(spec)["Part_1"] == "solid"


def test_at_run_start_never_raises(monkeypatch):
    from meshpipeline.application import model_spec as SPEC

    def boom(sid):
        raise OSError("disk")
    monkeypatch.setattr(SPEC, "load", boom)
    got = CS.at_run_start("s1", _notes("make it hex"), job_id="run-2", use_model=False)
    assert got["failed"] == "OSError" and got["edits"] == []


# #
# VER-any3: a spec change re-meshes the whole part, and promises nothing of the rest
# #

def test_a_spec_change_is_never_made_locally():
    from meshpipeline.engines import fea_local_rework as FLR
    notes = [{"id": "c0", "text": "Finer here", "change_of": "job-1", "faces": [{"id": "Face_4"}],
              "mark": {"ordinal": 1, "ask": {"kind": "finer", "source": "button"}}}]
    assert FLR.local_asks({"user_notes": notes})
    state = {"user_notes": notes, CS.STATE_KEY: {"edits": [{"path": "bodies.Part_1.treatment", "value": "shell"}]}}
    assert FLR.local_asks(state) is None
    assert CS.whole_why(state) and not CS.whole_why({"user_notes": notes})


def test_words_asking_more_than_sizes_are_never_promised_local(monkeypatch):
    from meshpipeline.engines import fea_local_rework as FLR
    monkeypatch.setenv("FEA_LOCAL_REWORK", "on")
    asks = [MA.read("Finer here")]
    kw = {"purpose": "structural", "asks": asks}
    assert FLR.will_be_local(**kw, words="Finer here")
    assert not FLR.will_be_local(**kw, words="finer here and make it a shell")
    assert not FLR.will_be_local(**kw, words="make it hexahedral")


def test_shell_local_route_steps_aside_for_a_spec_change():
    from meshpipeline.engines import shell_mark as SM
    change = {"marks": [{"ordinal": 1}], "other_notes": 0, "whole": CS.WHOLE_CLAUSE}
    assert SM.local_reasons(change, mode="on") == CS.WHOLE_CLAUSE


def test_the_reply_promises_nothing_of_the_rest_when_the_run_reads_the_words():
    f = CR.ChangeFacts(kind=CR.KIND_CHANGE, words="make this part a shell", faces=[{"id": "Face_3", "label": "Face 3"}],
                       read_by_run=True)
    said = CR.plain_reply(f)
    assert "stays as it is" not in said and "only" not in said and "whole part" in said
    assert "stay as it is" not in json.dumps(f.as_dict()["what_happens"])
    g = CR.ChangeFacts(kind=CR.KIND_CHANGE, words="make the mesh hexahedral", read_by_run=True)
    assert "whole part" in CR.plain_reply(g)


# #
# VER-any4: each thing said, told
# #

def _ws(tmp_path, record=None, quality=None):
    from meshpipeline.engines import shell_run as SR
    if record is not None:
        (tmp_path / SR.RECORD).write_text(json.dumps(record))
    if quality is not None:
        (tmp_path / "quality.json").write_text(json.dumps(quality))
    return tmp_path


def _state(path, value, quote, *, total=1):
    return {"user_notes": _notes(quote),
            "model_spec": {"bodies": {f"Part_{i}": {"name": f"Part {i}"} for i in range(1, total + 1)}},
            CS.STATE_KEY: {"of_job": "job-1", "bodies": total, "edits": [{"path": path, "value": value}],
                           "rows": [{"quote": quote, "set": [{"path": path, "value": value}]}], "failed": ""}}


def test_hex_made_everywhere_is_said_with_its_number(tmp_path):
    ws = _ws(tmp_path, {"made": True, "model_route": True, "elements": 41200,
                        "bodies_made": {"Part_1": {"mesh": "swept hexahedra", "hexa": 40000, "penta": 1200}}})
    rows = CS.tell(ws, _state("bodies.Part_1.treatment", "solid_hex", "make the mesh hexahedral"))
    assert rows[0]["status"] == "done"
    assert "meshed with hexahedra: 41,200 elements" in rows[0]["said"]
    assert any("41,200" in r for r in read_remarks(ws))
    assert CS.told_rows(ws)[0]["status"] == "done"


def test_hex_keeps_a_size_and_says_filled_holes(tmp_path, monkeypatch):
    from meshpipeline.engines import mark_measure as MM
    monkeypatch.setattr(MM, "previous_mesh", lambda ws, job: tmp_path)
    monkeypatch.setattr(MM, "surface", lambda p: {"cells": 117766, "faces": {"Face_1": {}, "Face_2": {}}})
    monkeypatch.setattr(MM, "size_at", lambda p, faces: 2.45)
    state = _state("bodies.Part_1.treatment", "solid_hex", "make the mesh hexahedral")
    spec = CS.sized(tmp_path, state, state["model_spec"])
    assert spec["bodies"]["Part_1"]["size_mm"] == 2.45 and "size_mm" not in state["model_spec"]["bodies"]["Part_1"]
    state[CS.STATE_KEY]["sizes"] = {"global_mm": 3.0, "bodies": {}}             # a size said wins over the delivered
    state[CS.STATE_KEY].pop("sized_mm", None)
    assert CS.sized(tmp_path, state, state["model_spec"])["bodies"]["Part_1"]["size_mm"] == 3.0
    ws = _ws(tmp_path, {"made": True, "model_route": True, "elements": 35000,
                        "model": {"filled_cross_holes_mm3": 19138.9, "cad_volume_mm3": 477164.0},
                        "bodies_made": {"Part_1": {"mesh": "swept hexahedra", "hexa": 20000, "penta": 15000}}})
    row = CS.tell(ws, state)[0]
    assert state[CS.STATE_KEY]["sized_mm"]["Part_1"] == {"mm": 3.0, "from": "said"}
    # hex made, but holes filled to sweep it: partly, said with the volume and the way to keep them
    assert row["status"] == "partly" and "holes across the sweep were filled" in row["said"]
    assert "19.1 cm3 (4% of the part's volume)" in row["said"] and '"tetrahedral"' in row["said"]


def test_hex_where_it_sweeps_is_the_next_best_said(tmp_path):
    ws = _ws(tmp_path, {"made": True, "model_route": True, "elements": 90000,
                        "bodies_made": {"Part_1": {"mesh": "hex and tets", "hexa": 30000, "tetra": 58000,
                                                   "pyramids": 2000}}})
    rows = CS.tell(ws, _state("bodies.Part_1.treatment", "solid_hex", "make the mesh hexahedral"))
    assert rows[0]["status"] == "partly" and "30,000 hexahedra" in rows[0]["said"] and "58,000 tetrahedra" in rows[0][
        "said"]


def test_no_hex_at_all_is_a_delivered_mesh_and_a_plain_line(tmp_path):
    ws = _ws(tmp_path, {"made": False, "why": "the part has no direction it can be swept along"},
             {"cells": 117000, "element_order": 2})
    rows = CS.tell(ws, _state("bodies.Part_1.treatment", "solid_hex", "make the mesh hexahedral"))
    assert rows[0]["status"] == "partly" and "next best" in rows[0]["said"] and "117,000" in rows[0]["said"]


def test_a_shell_on_one_body_of_six(tmp_path):
    ws = _ws(tmp_path, {"made": True, "treatments": {"shell": ["Part_3"], "solid": ["Part_1", "Part_2", "Part_4",
                                                                                     "Part_5", "Part_6"]},
                        "quads": 800, "trias": 20})
    rows = CS.tell(ws, _state("bodies.Part_3.treatment", "shell", "make this part a shell", total=6))
    assert rows[0]["status"] == "done" and "Part 3" in rows[0]["said"] and "820 shell elements" in rows[0]["said"]


def test_a_flow_mesh_says_what_it_cannot_take_and_the_way_on(tmp_path):
    rows = CS.tell(tmp_path, _state("bodies.Part_1.treatment", "solid_hex", "make the mesh hexahedral"), flow=True)
    assert rows[0]["status"] == "not_done" and "not for a flow mesh" in rows[0]["said"] and CS.FLOW_WAY in rows[0][
        "said"]


def test_a_reading_that_failed_is_said(tmp_path):
    CS.tell(tmp_path, {CS.STATE_KEY: {"of_job": "j", "edits": [], "rows": [], "failed": "TimeoutError"}})
    assert any("could not be read" in r for r in read_remarks(tmp_path))


def test_one_ask_one_line_the_notes_reader_drops_what_the_spec_made():
    sec = {"not_applied": ["make the mesh hexahedral", "a 0.1 mm fillet"], "requirements": {"not_mesh": [
        {"quote": "make the mesh hexahedral"}]}}
    state = _state("bodies.Part_1.treatment", "solid_hex", "make the mesh hexahedral")
    out = CS.absorb(sec, state)
    assert out["not_applied"] == ["a 0.1 mm fillet"] and out["requirements"]["not_mesh"] == []
    assert CS.absorb(sec, {}) is sec


def test_the_marks_row_reads_the_told_rows(tmp_path):
    from meshpipeline.application import mark_results as MR
    (tmp_path / CS.FILE).write_text(json.dumps({"rows": [
        {"quote": "make the mesh hexahedral", "status": "partly", "said": "You asked for hexahedral elements on the "
         "part: hex where it sweeps.", "why": "some spots of the part do not sweep"}]}))
    rows = MR._told({"openfoam_workspace": str(tmp_path)}, "make the mesh hexahedral")
    got = MR._from_told(rows, [])
    assert got["status"] == "partly" and got["why_not"]


# #
# VER-any5: "Elsewhere" when only the asked place moved
# #

def test_elsewhere_says_no_change_when_only_the_asked_place_moved(monkeypatch):
    import numpy as np

    from meshpipeline.engines import mark_measure as MM
    # as the real surface() carries them: each face's triangles as rows of node indices, shared along a common edge
    # (CHAT-N3: "elsewhere" is measured on the faces neither marked nor next to the mark - here Face_11 and Face_13
    # share nodes with the marked Face_12; the other 16 faces are away from it)
    faces = {f"Face_{i}": np.array([[3 * i, 3 * i + 1, 3 * i + 2]]) for i in range(1, 20)}
    faces["Face_11"] = np.array([[33, 34, 36]])
    faces["Face_13"] = np.array([[38, 39, 40]])
    monkeypatch.setattr(MM, "surface", lambda p: {"cells": 117766 if p == "prev" else 151990, "faces": faces})
    sizes = {"prev": 2.45, "now": 2.40}
    monkeypatch.setattr(MM, "size_at", lambda p, fs: sizes[str(p)])
    got = MM.elsewhere("now", {"zones": []}, "prev", ["Face_12"])
    assert got["moved"] is False and got["said"].startswith("Elsewhere: no change measured")
    assert "117,766 to 151,990 elements, from the change you asked for" in got["said"]
    sizes["now"] = 1.6                                            # the rest really got finer: said as finer
    got = MM.elsewhere("now", {"zones": []}, "prev", ["Face_12"])
    assert got["moved"] is True and "got finer" in got["said"]
