# Responsibility: Verify fault 6 (11 Dec): a FIRST message typed before any route keeps what it asks of the mesh and the
# faces picked with it (NOTE-45) - "I want this to be solid, everything else a shell" with a face of the block picked
# reads the block solid and the other five shells with no question; "FEA, 5 mm overall" and "FEA, 0.5 mm here" (a face
# picked) reach the notes and the card. A whole-model size the model's reading left as a note only is set on the card
# (NOTE-46), so the card, the plan and the chat agree; the one question about a place not found is asked once, never
# again in new words on every later message (NOTE-47).
# Boundaries: pure - a six-body box built here (no customer file); the model reader and the store are stood in for.
from __future__ import annotations

from types import SimpleNamespace

from meshpipeline.agents.intake import model_spec_reader as R
from meshpipeline.agents.intake.flow import route_answer_asks_more, route_question
from meshpipeline.application import model_spec as SPEC
from meshpipeline.contracts import model_spec as MS
from meshpipeline.contracts import user_notes as UN
from meshpipeline.engines import promises as PR

GREETING = "Got your part. Say what you need, or click faces or bodies on it and tell me what to do with them."
BLOCK_TOP = {"id": "Part_6_Face_6", "label": "Part 6 face 6 · flat 40 × 40 mm"}
SOLID_REST_SHELL = "I want this to be solid, everything else a shell"


def _plate(pid: str, name: str, lo, hi) -> dict:
    size = sorted((h - lo_ for lo_, h in zip(lo, hi, strict=True)), reverse=True)
    thin = "xyz"[min(range(3), key=lambda k: hi[k] - lo[k])]
    return {"id": pid, "name": name, "size_mm": size, "box_mm": [list(lo), list(hi)], "thin_axis": thin,
            "thickness_mm": size[-1], "holes": []}


def box_facts() -> dict:
    """A base plate, four walls and a 40 mm block standing on the base (the said_done panels case, built here)."""
    bodies = [_plate("Part_1", "Bottom_Plate", (0, 0, 0), (400, 400, 30)),
              _plate("Part_2", "Y_Panel", (0, 0, 30), (400, 10, 430)),
              _plate("Part_3", "mY_Panel", (0, 390, 30), (400, 400, 430)),
              _plate("Part_4", "Z_Panel", (0, 10, 30), (10, 390, 430)),
              _plate("Part_5", "mZ_Panel", (390, 10, 30), (400, 390, 430)),
              {**_plate("Part_6", "Block", (180, 180, 30), (220, 220, 70)), "thin_axis": "", "thickness_mm": 40}]
    return {"bodies": bodies, "neighbours": [["Part_1", f"Part_{k}"] for k in range(2, 7)], "up": "z"}


def _notes(first: str, faces=(), *, asked: str = GREETING, then: str = "go") -> list[tuple[str, int]]:
    msgs = [{"role": "assistant", "content": asked},
            {"role": "user", "content": first, **({"faces": list(faces)} if faces else {})},
            {"role": "assistant", "content": "Okay, an FEA mesh. Checking your part."},
            {"role": "user", "content": then}]
    notes, _ = UN.capture(msgs, (), consumer="intake", route_question=route_question,
                          asks_more=route_answer_asks_more)
    return [(n["text"], len(n.get("faces") or [])) for n in notes]


# NOTE-45: the first message is kept as the user's note, with its picks, whether or not the intake quoted it
def test_a_first_message_with_a_size_is_kept_though_nothing_quoted_it():
    assert _notes("FEA, 5 mm overall") == [("FEA, 5 mm overall", 0)]
    assert _notes("FEA mesh, 300k elements") == [("FEA mesh, 300k elements", 0)]
    assert _notes("FEA, 0.5 mm here", [BLOCK_TOP]) == [("FEA, 0.5 mm here", 1)]
    assert _notes(SOLID_REST_SHELL, [BLOCK_TOP]) == [(SOLID_REST_SHELL, 1)]


def test_a_first_message_that_only_names_the_route_is_no_note():
    assert _notes("FEA please") == []
    assert _notes("Structural FEA mesh") == []
    # the answer to a route question keeps its own rules (NOTE-29): the route words alone are no note
    assert _notes("FEA shell mesh", asked="What are you meshing this for?") == []


def test_only_the_first_message_is_kept_unquoted():
    msgs = [{"role": "assistant", "content": GREETING}, {"role": "user", "content": "FEA please"},
            {"role": "assistant", "content": "Okay."}, {"role": "user", "content": "how fine is 5 mm overall?"}]
    notes, _ = UN.capture(msgs, (), consumer="intake", route_question=route_question,
                          asks_more=route_answer_asks_more)
    assert notes == []              # later messages reach the notes as before: quoted by the intake, or picked with


# the first message's words + pick read into the card exactly as if typed at the plan step
def test_this_with_a_picked_face_of_a_body_names_that_body():
    spec = R.rules_read([{"text": SOLID_REST_SHELL, "faces": [BLOCK_TOP]}], box_facts())
    t = MS.treatments(spec)
    assert t["Part_6"] == "solid" and all(t[f"Part_{k}"] == "shell" for k in range(1, 6))
    assert spec["question"] == ""                         # the click is made: never asked for again
    assert [s["status"] for s in spec["said"]] == ["applied"]


def test_this_with_no_pick_asks_which_one():
    spec = R.rules_read([{"text": SOLID_REST_SHELL}], box_facts())
    assert MS.treatments(spec) == {} and "Click it" in spec["question"]


def test_a_whole_part_size_beside_a_pending_body_is_set_on_its_own():
    spec = R.rules_read([{"text": SOLID_REST_SHELL}, {"text": "use 5 mm on the whole part"}], box_facts())
    assert spec["question"]                              # the body is still asked about ...
    assert spec["options"]["global_size_mm"] == 5.0      # ... and the size is set all the same
    row = next(s for s in spec["said"] if s["text"] == "use 5 mm on the whole part")
    assert row["status"] == "applied"


def test_first_message_sizes():
    overall = R.rules_read([{"text": "FEA, 5 mm overall"}], box_facts())
    assert overall["options"] == {"global_size_mm": 5.0} and overall["faces"] == {}
    here = R.rules_read([{"text": "FEA, 0.5 mm here", "faces": [BLOCK_TOP]}], box_facts())
    assert here["faces"] == {"Part_6_Face_6": {"size_mm": 0.5, "role": ""}} and not here.get("options")


def test_this_whole_part_with_a_pick_is_no_whole_model_size():
    assert MS.read_options("make this whole part 3 mm") == []
    assert [k for k, _v, _t in MS.read_options("the entire model at 3 mm")] == ["global_size_mm"]
    assert [k for k, _v, _t in MS.read_options("use 5 mm on the whole part")] == ["global_size_mm"]


# NOTE-46: the model's reading kept the whole-part size as a note only - the card sets it, the chat's outcome agrees
def _model_spec(rows: list[dict], options: dict | None = None) -> dict:
    spec = MS.fold(MS.brief_rows(rows), bodies=[f"Part_{k}" for k in range(1, 7)])
    if options:
        spec["options"] = dict(options)
    spec.update(brief=MS.brief_rows(rows), question="", by="model",
                said=[{"text": r["quote"], "applied_as": "", "status": r["status"], "why": ""} for r in rows
                      if r["status"] != "noted"])
    return spec


def test_a_whole_part_size_the_model_only_noted_is_set():
    noted = {"id": "B1", "about": {"kind": "model", "ids": [], "name": ""}, "point": "Use 5 mm mesh size across the "
             "whole part", "weight": "stated", "quote": "use 5 mm on the whole part", "status": "noted", "why": "",
             "set": []}
    words = [{"text": "use 5 mm on the whole part"}]
    out = R.with_missed_treatments(_model_spec([noted]), words, box_facts())
    assert out["options"]["global_size_mm"] == 5.0
    assert len(out["brief"]) == 1 and out["brief"][0]["status"] == "applied"     # the model's own row, now setting it
    got = PR.turn_outcome({"text": "use 5 mm on the whole part"}, out)
    assert [g["status"] for g in got] == [PR.SET]


def test_the_models_own_size_is_never_overwritten():
    row = {"id": "B1", "about": {"kind": "model", "ids": [], "name": ""}, "point": "Elements about 4 mm",
           "weight": "stated", "quote": "use 5 mm on the whole part", "status": "applied", "why": "",
           "set": [{"path": "options.global_size_mm", "value": 4.0}]}
    out = R.with_missed_treatments(_model_spec([row], {"global_size_mm": 4.0}), [{"text": row["quote"]}], box_facts())
    assert out["options"]["global_size_mm"] == 4.0 and len(out["brief"]) == 1


# NOTE-47: one place not found, one question - not again in new words on every later message
def test_the_question_about_one_place_is_asked_once(monkeypatch):
    unplaced = {"id": "B1", "about": {"kind": "part", "ids": [], "name": "this part"}, "point": "Solid, the rest shell",
                "weight": "stressed", "quote": SOLID_REST_SHELL, "status": "next_best", "why": "not found", "set": []}
    wordings = iter(["Which body should remain solid?", "Which body should be solid? Please click it."])

    def reading(words, facts, **kw):
        return {**_model_spec([unplaced]), "question": next(wordings)}

    monkeypatch.setattr(R, "read_sync", reading)
    monkeypatch.setattr(SPEC, "save", lambda sid, record: None)
    record, ask = SPEC._read_into("s", {}, [{"text": SOLID_REST_SHELL}], box_facts(), "k1", route="fea",
                                  owner_id="o", use_model=True)
    assert ask == "Which body should remain solid?"
    _record, again = SPEC._read_into("s", record, [{"text": SOLID_REST_SHELL},
                                                   {"text": "roughly how many elements is that now?"}],
                                     box_facts(), "k2", route="fea", owner_id="o", use_model=True)
    assert again == ""


def test_a_new_place_not_found_is_still_asked(monkeypatch):
    def row(quote):
        return {"id": "B1", "about": {"kind": "feature", "ids": [], "name": "the flanges"}, "point": "2 mm there",
                "weight": "stated", "quote": quote, "status": "next_best", "why": "not found", "set": []}

    got = iter([{**_model_spec([row("2 mm on the flanges")]), "question": "Which are the flanges?"},
                {**_model_spec([row("1 mm on the threads")]), "question": "Where are the threads?"}])
    monkeypatch.setattr(R, "read_sync", lambda words, facts, **kw: next(got))
    monkeypatch.setattr(SPEC, "save", lambda sid, record: None)
    record, ask = SPEC._read_into("s", {}, [], box_facts(), "k1", route="fea", owner_id="o", use_model=True)
    _record, again = SPEC._read_into("s", record, [], box_facts(), "k2", route="fea", owner_id="o", use_model=True)
    assert (ask, again) == ("Which are the flanges?", "Where are the threads?")


def test_words_of_keep_the_first_message_and_its_pick():
    session = SimpleNamespace(messages=[{"role": "assistant", "content": GREETING},
                                        {"role": "user", "content": SOLID_REST_SHELL, "faces": [BLOCK_TOP]}],
                              user_notes=[])
    words = SPEC.words_of(session)
    assert words and words[0]["text"] == SOLID_REST_SHELL and words[0]["faces"][0]["id"] == "Part_6_Face_6"
