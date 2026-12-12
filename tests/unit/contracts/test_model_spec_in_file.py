# Responsibility: Verify NOTE-spec11 - a row says "applied" only when the solver file carries it: the bolts, supports,
# loads, analysis and materials of a spec are "not possible yet" with a plain reason while the deck writer does not write
# them, the card's file list marks them "not in the file yet", the simple reading and the model's reading record the
# same, the untied-body sentence never says the file joins a body; and once a piece is written its row is applied.
# Boundaries: pure - specs and facts are built here; the written set is patched for the "written" side.
from __future__ import annotations

import pytest

from meshpipeline.agents.intake import brief_reader as BR
from meshpipeline.agents.intake import model_spec_reader as R
from meshpipeline.contracts import model_spec as MS
from meshpipeline.engines import body_treatment as BT


def _spec() -> dict:
    return MS.clean({
        "analysis": ["modal", "static"],
        "bodies": {"Part_1": {"treatment": "solid", "material": "aluminium"}, "Part_2": {"treatment": "shell"}},
        "connections": [{"kind": "bolt", "between": ["Part_1", "Part_2"], "at": "holes", "element": "CBUSH"}],
        "constraints": [{"kind": "spc", "at": "Part_1", "dofs": "123456"}],
        "loads": [{"kind": "grav", "g": 1.0, "axes": ["x", "y", "z"]}],
        "options": {"modes": 20, "global_size_mm": 5.0}})


def _row(rows, key):
    return [r for r in rows if r["key"] == key]


@pytest.fixture
def nothing_written(monkeypatch):
    monkeypatch.setattr(MS, "DECK_WRITTEN", frozenset())


@pytest.fixture
def all_written(monkeypatch):
    monkeypatch.setattr(MS, "DECK_WRITTEN", frozenset(MS.DECK_PIECES))


def test_deck_rows_are_not_applied_while_the_file_holds_the_mesh_only(nothing_written):
    rows = MS.requirements(_spec(), parts=[{"id": "Part_1"}, {"id": "Part_2"}])
    for key in ("analysis", "connections", "constraints", "loads", "material", "modes"):
        got = _row(rows, key)
        assert got, key
        assert all(r["status"] == "not_possible" and "not in the solver file yet" in r["why"] for r in got), key
    # the bolts' reason says the parts are not joined in the file
    assert "not joined" in _row(rows, "connections")[0]["why"]
    # the mesh's own settings stay applied
    assert all(r["status"] == "applied" for r in _row(rows, "treatment"))
    assert all(r["status"] == "applied" for r in _row(rows, "global_size_mm"))


def test_the_file_list_marks_every_line_not_written(nothing_written):
    lines = MS.deck_lines(_spec())
    deck_only = [line for line in lines if not line.startswith("mesh:")]
    assert deck_only and all(line.endswith(MS.NOT_IN_FILE_LINE) for line in deck_only)
    assert all(not line.endswith(MS.NOT_IN_FILE_LINE) for line in lines if line.startswith("mesh:"))


def test_once_written_the_rows_are_applied(all_written):
    rows = MS.requirements(_spec(), parts=[{"id": "Part_1"}, {"id": "Part_2"}])
    for key in ("analysis", "connections", "constraints", "loads", "material", "modes"):
        assert all(r["status"] == "applied" for r in _row(rows, key)), key
    assert not any(line.endswith(MS.NOT_IN_FILE_LINE) for line in MS.deck_lines(_spec()))


def test_pieces_of_each_setting():
    assert MS.pieces_of("connections", [{"kind": "bolt"}, {"kind": "bonded"}]) == ["bolts"]
    assert MS.pieces_of("connections", [{"kind": "bonded"}]) == []          # a bonded join is a mesh tie
    assert MS.pieces_of("loads", [{"kind": "grav"}]) == ["gravity"]
    assert MS.pieces_of("constraints", [{"kind": "spc", "at": "Part_1"}]) == ["supports"]
    assert MS.pieces_of("options.modes", 10) == ["analysis"]
    assert MS.pieces_of("options.global_size_mm", 5) == []
    assert MS.pieces_of("bodies.Part_1.material", "steel") == ["materials"]
    assert MS.pieces_of("bodies.Part_1.treatment", "shell") == []


def test_a_brief_row_carrying_a_deck_piece_is_not_applied(nothing_written):
    rows = BR.placed([{"about": {"kind": "model", "ids": [], "name": ""}, "point": "Each bolt a CBUSH",
                       "status": "applied", "why": "",
                       "set": [{"path": "connections", "value": [{"kind": "bolt", "between": ["Part_1", "Part_2"]}]}]},
                      {"about": {"kind": "part", "ids": ["Part_1"], "name": ""}, "point": "Shell",
                       "status": "applied", "why": "", "set": [{"path": "bodies.Part_1.treatment", "value": "shell"}]}])
    assert rows[0]["status"] == "not_possible" and "not in the solver file yet" in rows[0]["why"]
    assert rows[1]["status"] == "applied"


def test_the_card_never_shows_a_stored_brief_row_as_applied(nothing_written):
    spec = _spec()
    spec["brief"] = [{"id": "B1", "about": {"kind": "model", "ids": [], "name": ""}, "point": "Modal analysis",
                      "weight": "stated", "quote": "modal analysis", "source": "", "status": "applied", "why": "",
                      "set": [{"path": "analysis", "value": ["modal"]}]}]
    row = next(r for r in MS.requirements(spec, parts=[{"id": "Part_1"}]) if r.get("brief") == "B1")
    assert row["status"] == "not_possible" and "not in the solver file yet" in row["why"]


def test_the_simple_reading_records_deck_asks_as_not_in_the_file(nothing_written):
    from tests.unit.agents.intake.test_model_spec_reader import SATELLITE, satellite_facts

    spec = R.rules_read([{"text": SATELLITE}], satellite_facts())
    deck_asks = [s for s in spec["said"] if any(w in s["text"].lower() for w in ("cbush", "grav", "spc"))]
    assert deck_asks
    assert all(s["status"] != "applied" and "not in the solver file yet" in s["why"] for s in deck_asks)
    # a mesh-only ask stays applied
    shells = [s for s in spec["said"] if "quad shells" in s["text"].lower()]
    assert shells and shells[0]["status"] == "applied"


def test_the_untied_body_sentence_never_says_the_file_joins_it():
    words = BT.NOT_TIED_WORDS.format(names="Base plate", they="it is", them="it")
    assert "not in the solver file yet" in words and "join them." not in words
    assert "deck's connections join" not in words


# NOTE-spec11b (11 Dec): "mesh this for stress" names what the mesh is for. In a model the run does not build it asks
# nothing of the solver file, so its row is applied - not "Not possible yet". Modes still ask for the file.
def test_naming_the_analysis_alone_asks_for_a_mesh_not_for_solver_cards():
    spec = MS.clean({"analysis": ["static"], "options": {"modes": 12}})
    assert not MS.builds_model(spec)
    assert MS.asked_of_file("analysis", ["static"], spec) == []
    rows = MS.requirements(spec, parts=[{"id": "Part_1"}])
    assert [r["status"] for r in _row(rows, "analysis")] == ["applied"]
    assert all(r["status"] == "not_possible" and r["why"] == MS.NOT_BUILT_WHY for r in _row(rows, "modes"))
    # a brief row that only names the analysis reads the same
    spec["brief"] = [{"id": "B1", "about": {"kind": "model", "ids": [], "name": ""},
                      "point": "Mesh this for stress analysis", "weight": "stated", "quote": "mesh this for stress",
                      "source": "", "status": "applied", "why": "", "set": [{"path": "analysis", "value": ["static"]}]}]
    row = next(r for r in MS.requirements(spec, parts=[{"id": "Part_1"}]) if r.get("brief") == "B1")
    assert row["status"] == "applied" and not row["why"]


def test_in_a_model_the_run_builds_the_analysis_still_asks_for_the_file(nothing_written):
    spec = MS.clean({"analysis": ["static"], "constraints": [{"kind": "spc", "at": "Part_1", "dofs": "123456"}]})
    assert MS.asked_of_file("analysis", ["static"], spec) == ["analysis"]
    rows = MS.requirements(spec, parts=[{"id": "Part_1"}])
    assert all(r["status"] == "not_possible" for r in _row(rows, "analysis"))

