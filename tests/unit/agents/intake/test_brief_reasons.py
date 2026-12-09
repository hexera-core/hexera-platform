# Responsibility: Verify the fixes after the live test of 2026-12-09 (NOTE-spec6), on the six briefs with stand-in model
# answers: (1) why the model's reading did not come through is always said in plain words and carried as `by_why`; an
# answer cut off at its token allowance is read again in halves, one not valid JSON is asked again once with what was
# wrong, the rows that came through whole are kept; no time limit of the reader's own. (2) The rules reading - the last
# resort, said on the card as the simple reading - never invents joins (bolts only between parts the words bolt
# together, "bolted to the floor" is a support, welds bonded are bonded), always applies a size, and never turns a line
# addressed to the system into a question. (3) The model side: a count of elements gets a setting, a place the facts do
# not name is a click question (never "not possible"), a CFD brief's layers and first cell are settings the run takes,
# the solver and deadlines are noted rows. (4) The pieces underneath: the brief's own answer allowance reaches the
# router, a cut-off answer is never kept by the decision cache, the run's mesh reading takes the brief's mesh asks.
# Boundaries: pure - the model is stood in for; the briefs are tests/unit/agents/intake/brief_cases.py.
from __future__ import annotations

import asyncio
import json

from tests.unit.agents.intake.brief_cases import CASES

from meshpipeline.agents.intake import brief_reader as BR
from meshpipeline.agents.intake import model_spec_reader as R
from meshpipeline.contracts import model_spec as MS


def _row(kind, ids, point, quote, *, weight="stated", status="noted", why="", sets=(), name=""):
    return {"about": {"kind": kind, "ids": list(ids), "name": name}, "point": point, "weight": weight, "quote": quote,
            "source": 0, "status": status, "why": why, "set": list(sets)}


class _Round:
    """What the router hands back: text, why it stopped, tokens used."""

    def __init__(self, text, finish="stop", tokens=0):
        self.assistant_text, self.finish_reason, self.output_tokens, self.ok = text, finish, tokens, True


def _quotes_rows(text):
    """One noted row per sentence of the text it is shown (what a stand-in model 'reads')."""
    import re
    return [_row("general", [], s[:60], s) for s in re.split(r"(?<=[.!?])\s+", text) if len(s.strip()) > 12]


def _shown(messages):
    return " ".join(i["text"] for i in json.loads(messages[1]["content"])["INPUT"])


def _read(case, ask):
    c = CASES[case]
    return R.read_sync([{"text": c["text"], "source": "chat message"}], c["facts"], ask_fn=ask)


# #
# (1) why, said; cut off -> halves; not JSON -> asked again once
# #

def test_an_answer_cut_off_at_its_allowance_is_read_again_in_halves():
    calls = []

    async def ask(messages):
        text = _shown(messages)
        calls.append(len(text))
        full = json.dumps({"rows": _quotes_rows(text), "question": ""})
        if len(text) > 400:                       # too much to answer in one go: cut off part way, like the live run
            return _Round(full[:300], "length", 2048)
        return _Round(full)

    spec = _read("bracket", ask)
    assert spec["by"] == "model" and "by_why" not in spec
    assert len(calls) >= 3 and calls[0] > max(calls[1:])                       # the whole, then smaller parts
    quotes = " ".join(r["quote"] for r in spec["brief"])
    assert "1200 N vertical" in quotes and "3 mm is fine" in quotes            # nothing of the brief lost


def test_when_nothing_comes_through_the_reason_is_said_and_the_simple_reading_is_marked():
    async def ask(messages):
        return _Round('{"rows": [{"about": {"kind": "general"', "length", 2048)

    spec = _read("sloppy", ask)                         # too short to split: the reason stands
    assert spec["by"] == "rules"
    assert "cut off at 2048 tokens" in spec["by_why"]
    assert MS.clean(spec)["by_why"] == spec["by_why"]                        # kept with the stored reading


def test_the_rows_that_came_through_whole_are_kept_from_a_cut_off_answer():
    text = CASES["sloppy"]["text"]
    rows = [_row("general", [], "asap", "can u mesh this asap"), _row("part", ["Part_1"], "alu", "alu")]
    cut = json.dumps({"rows": rows + [_row("general", [], "x", "fix the bottom holes")], "question": ""})[:-60]

    async def ask(messages):
        return _Round(cut, "length", 2048)

    spec = R.read_sync([{"text": text}], CASES["sloppy"]["facts"], ask_fn=ask)
    assert spec["by"] == "model" and [r["point"] for r in spec["brief"]] == ["asap", "alu"]
    assert "the first 2 points that came through whole are kept" in spec["by_why"]


def test_an_answer_that_is_not_json_is_asked_again_once_with_what_was_wrong():
    seen = []

    async def ask(messages):
        seen.append(messages)
        if len(seen) == 1:
            return _Round('{"rows": [ {"about": } ]}')
        return _Round(json.dumps({"rows": _quotes_rows(_shown(messages)), "question": ""}))

    spec = _read("impeller", ask)
    assert spec["by"] == "model" and len(seen) == 2
    assert "not valid JSON at character" in seen[1][-1]["content"]           # the error fed back
    assert seen[1][-2]["role"] == "assistant"


def test_twice_not_json_says_both_reasons():
    async def ask(messages):
        return _Round("Sorry, I cannot help with that.")

    spec = _read("sloppy", ask)
    assert spec["by"] == "rules"
    assert spec["by_why"] == "the answer holds no JSON object; again after one retry: the answer holds no JSON object"


def test_a_route_failure_is_said_in_plain_words():
    async def ask(messages):
        raise BR.ModelFailed("intake:timeout")

    spec = _read("sloppy", ask)
    assert spec["by"] == "rules" and spec["by_why"] == "the model route timed out (intake:timeout)"


def test_the_reader_sets_no_time_limit_of_its_own():
    assert R.MODEL_TIMEOUT_S is None

    async def slow(messages):
        await asyncio.sleep(0.05)
        return json.dumps({"rows": _quotes_rows(_shown(messages)), "question": ""})

    assert _read("sloppy", slow)["by"] == "model"


def test_parse_says_where_the_json_breaks():
    got, why = BR.parse('{"rows": [1, 2,, 3]}')
    assert got is None and why.startswith("the answer is not valid JSON at character 15 of 20")
    assert BR.parse('```json\n{"rows": [], "question": ""}\n```')[0] == {"rows": [], "question": ""}
    assert BR.parse('{"question": ""}')[1] == 'the answer has no "rows" list'


# #
# (2) the rules reading: safe
# #

def test_rules_never_bolt_parts_the_words_do_not_bolt_together():
    spec = R.rules_read([{"text": CASES["frame"]["text"]}], CASES["frame"]["facts"])
    kinds = {c["kind"] for c in spec["connections"]}
    assert kinds == {"bonded"}                                                # welds bonded; the floor bolts join nothing
    assert sorted(sorted(c["between"]) for c in spec["connections"]) == [
        ["Part_1", "Part_2"], ["Part_1", "Part_3"], ["Part_2", "Part_4"], ["Part_3", "Part_4"]]   # W1, W2, W3
    assert MS.treatments(spec)["Part_5"] == "leave_out" and MS.treatments(spec)["Part_6"] == "leave_out"
    assert spec["constraints"] == [{"kind": "spc", "at": "Part_1", "dofs": "123456", "via": None}]   # bolted to the floor
    assert spec["loads"][0]["value"] == 5000.0 and spec["loads"][0]["at"] == "Part_4"
    assert spec["bodies"]["Part_4"]["size_mm"] == 2.0                          # W3 refined: the parts it joins


def test_welds_bonded_with_no_parts_named_bond_the_touching_parts_kept():
    facts = CASES["frame"]["facts"]
    spec = R.rules_read([{"text": "Model the welds as bonded. Ignore the small cable clips."}], facts)
    pairs = sorted(sorted(c["between"]) for c in spec["connections"])
    assert {c["kind"] for c in spec["connections"]} == {"bonded"}
    assert pairs == [["Part_1", "Part_2"], ["Part_1", "Part_3"], ["Part_2", "Part_4"], ["Part_3", "Part_4"]]


def test_rules_always_apply_a_size_and_never_ask_about_a_line_to_the_system():
    spec = R.rules_read([{"text": CASES["bracket"]["text"]}], CASES["bracket"]["facts"])
    assert spec["question"] == ""
    assert not any("system" in s["text"].lower() for s in spec["said"])      # dropped, never a row nor a question
    assert spec["options"]["global_size_mm"] == 3.0                           # "Mesh size elsewhere: 3 mm is fine."
    assert spec["options"]["elements_across"] == 3
    assert not any(s["why"] == MS.NO_SETTING_WHY and "mm" in s["text"] for s in spec["said"])
    assert spec["constraints"] == [{"kind": "spc", "at": "bolts_of:Feature_1", "dofs": "123456", "via": None}]
    assert spec["loads"][0]["at"] == "Feature_3" and spec["loads"][0]["value"] == 1200.0     # the centre hole
    assert spec["connections"] == []


def test_rules_read_the_impeller_and_the_email_without_junk():
    imp = R.rules_read([{"text": CASES["impeller"]["text"]}], CASES["impeller"]["facts"])
    assert MS.treatments(imp)["Part_2"] == "leave_out"                        # stays out after "use tets"
    assert imp["options"]["wall_elements"] == 3
    assert imp["constraints"][0]["at"] == "bolts_of:Feature_1"                # the bore, not the 7-hole ring
    man = R.rules_read([{"text": CASES["manifold"]["text"]}], CASES["manifold"]["facts"])
    assert man["constraints"] == [] and man["analysis"] == []                 # no "support@" SPC, no signature "thermal"
    assert man["options"] == {"layers": 10, "first_layer_mm": 0.02}


def test_the_satellite_still_bolts_every_plate_together():
    from tests.unit.agents.intake.test_model_spec_reader import SATELLITE, satellite_facts
    spec = R.rules_read([{"text": SATELLITE}], satellite_facts())
    assert len(spec["connections"]) == 12 and {c["element"] for c in spec["connections"]} == {"CBUSH"}


# #
# (3) the model side
# #

def test_a_place_not_found_is_a_click_question_never_not_possible():
    c = CASES["manifold"]
    answer = {"rows": [_row("feature", [], "Ignore the drain boss", "The small drain boss at the bottom can be ignored",
                            status="not_possible", why="not identified", name="drain boss")], "question": ""}

    async def ask(messages):
        return json.dumps(answer)

    spec = R.read_sync([{"text": c["text"]}], c["facts"], ask_fn=ask)
    row = spec["brief"][0]
    assert row["status"] == "next_best" and row["why"] == BR.CLICK_WHY
    assert "drain boss" in spec["question"] and "Click" in spec["question"]


def test_mesh_asks_are_settings_a_cfd_brief_included():
    c = CASES["manifold"]
    answer = {"rows": [
        _row("model", [], "10 layers, first cell 0.02 mm", "Boundary layers: 10 layers, first cell around 0.02 mm",
             status="applied", sets=[{"path": "options.layers", "value": 10},
                                     {"path": "options.first_layer_mm", "value": 0.02}]),
        _row("general", [], "Solver Fluent 2024 R2", "We will run it in Fluent 2024 R2."),
        _row("general", [], "Results by Friday the 11th", "We need results by Friday the 11th.")], "question": ""}

    async def ask(messages):
        return json.dumps(answer)

    spec = R.read_sync([{"text": c["text"]}], c["facts"], ask_fn=ask)
    assert spec["options"] == {"layers": 10, "first_layer_mm": 0.02}
    assert [r["status"] for r in spec["brief"]] == ["applied", "noted", "noted"]
    for words in ("options.layers", "options.first_layer_mm", "options.wall_elements", "options.elements_across",
                  "options.global_size_mm", "Fluent 2024 R2", "click it in `question`"):
        assert words in BR.SYSTEM + BR._settings()


def test_a_count_of_elements_gets_a_setting_and_says_what_it_does():
    assert MS.edit_ok("options.wall_elements", 3) and not MS.edit_ok("options.wall_elements", 99)
    assert MS.edit_ok("options.elements_across", 3) and MS.edit_ok("options.cells_across", 20)
    assert {k: v for k, v, _ in MS.read_options("the blades need at least 3 elements through the thickness")} \
        == {"wall_elements": 3}
    assert {k: v for k, v, _ in MS.read_options("at least 3 elements across the bend radius")} \
        == {"elements_across": 3}
    rows = BR.placed(MS.brief_rows([_row("feature", [], "3 across the bend", "at least 3 elements across the bend",
                                         status="applied", sets=[{"path": "options.elements_across", "value": 3}])]))
    assert rows[0]["status"] == "next_best" and rows[0]["why"] == BR.ACROSS_WHY


# #
# (4) underneath: the allowance, the cache, the run's mesh reading
# #

def test_the_brief_allowance_reaches_a_router_that_takes_one_and_not_one_that_does_not():
    from meshpipeline.contracts import model_inference as MI

    class New:
        async def call_intake_model(self, messages, job_id="", user_id="", name="Intake", tools=None, max_tokens=None):
            return max_tokens

    class Old:
        async def call_intake_model(self, messages, job_id="", user_id="", name="Intake", tools=None):
            return "asked"

    old = MI._r
    try:
        MI._r = lambda: New()
        assert asyncio.run(MI.call_intake_model([], max_tokens=12000)) == 12000
        MI._r = lambda: Old()
        assert asyncio.run(MI.call_intake_model([], max_tokens=12000)) == "asked"
    finally:
        MI._r = old


def test_a_cut_off_answer_is_never_kept_by_the_decision_cache():
    from meshpipeline.contracts.decision_cache import _usable
    from meshpipeline.contracts.model_inference import ModelRoundResult
    assert _usable(ModelRoundResult(assistant_text='{"rows": []}', finish_reason="stop"))
    assert not _usable(ModelRoundResult(assistant_text='{"rows": [', finish_reason="length"))


def test_the_runs_mesh_reading_takes_the_briefs_mesh_asks_where_the_notes_said_none():
    from meshpipeline.engines import mesh_requirements as MR
    spec = {**MS.empty(), "options": {"layers": 10, "first_layer_mm": 0.02, "global_size_mm": 3.0, "wall_elements": 3},
            "brief": [_row("model", [], "layers", "Boundary layers: 10 layers", status="applied",
                           sets=[{"path": "options.layers", "value": 10}])]}
    flow = MR.with_spec(MR.section("none"), {"model_spec": spec}, route=MR.FLOW)
    req = flow["requirements"]
    assert flow["status"] == "used" and req["layers"]["count"] == 10 and req["layers"]["first_mm"] == 0.02
    assert req["sizes"]["global_mm"] == 3.0 and "wall_elements" not in (req.get("controls") or {})
    assert any(r["quote"] == "Boundary layers: 10 layers" for r in req["rows"])
    fea = MR.with_spec(MR.section("none"), {"model_spec": spec}, route="fea")["requirements"]
    assert fea["controls"]["wall_elements"]["value"] == 3 and fea["layers"]["count"] is None
    # the notes' own value stands
    noted = MR.section("used", requirements={**MR.empty(), "sizes": {**MR.empty()["sizes"], "global_mm": 5.0}})
    assert MR.with_spec(noted, {"model_spec": spec}, route="fea")["requirements"]["sizes"]["global_mm"] == 5.0
    # nothing asked: the section as it was
    assert MR.with_spec(noted, {"model_spec": MS.empty()}, route="fea") == noted
