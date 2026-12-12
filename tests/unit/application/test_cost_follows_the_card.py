# Responsibility: Verify that the cost said before the run follows what the card holds. NOTE-57 (dev, 11 Dec,
#       panels.step, Block picked, "I want this to be solid, everything else a shell"): the card said "Shell: 5 parts;
#       solid: Block" while the cost stayed the all-solid plan ("at least 8.3 million elements, about 65 minutes,
#       refinement down to about 1 mm at the thin walls"). Now a mix is costed as the run builds it: shells by the shell
#       plan, the solid bodies by the solid path, with nothing typed too, and the check's all-solid numbers are never
#       given as this model's. NOTE-48 (exercise_jion, "put 1 mm elements on the threads" on a part with no threads):
#       the chat said not set, but the plan held "1 mm elements over the whole part" and the count was 110,890 at 1 mm.
#       Now the plan and its count are the plan with nothing typed.
# Boundaries: parts built in the test (OCP + gmsh, skipped without them), measured, extracted and planned in-process;
#       the store, the check and the readers' answers are faked. No mesh is made.
from __future__ import annotations

import json

import pytest

pytest.importorskip("OCP.BRepPrimAPI")
pytest.importorskip("gmsh")

from tests import fea_fixtures as fx  # noqa: E402

from meshpipeline.application import plan_cost as PC  # noqa: E402

#: three 2 mm sheets and a 40 mm block, apart: an assembly of four bodies (Part_1..Part_4 in this order)
SHEETS = ("Part_1", "Part_2", "Part_3")
BLOCK = "Part_4"


def _panels():
    return fx._compound(fx._box(0, 0, 0, 150, 150, 2), fx._box(0, 0, 40, 150, 150, 2), fx._box(0, 0, 80, 150, 150, 2),
                        fx._box(200, 0, 0, 40, 40, 40))


@pytest.fixture(scope="module")
def panels(tmp_path_factory):
    d = tmp_path_factory.mktemp("panels")
    return fx.write_step(_panels(), d / "panels.step")


def test_a_mix_is_counted_as_the_run_builds_it_never_as_all_solid(panels, tmp_path):
    from tests.unit.engines.test_fea_driver import _stage

    from meshpipeline.engines import fea_driver as FD

    mix = {"shell": list(SHEETS), "solid": [BLOCK], "out": []}
    sides = PC.mix_counts(panels, 1.0, mix, tmp_path / "mix")
    a = sides["after"]
    assert a["shell"] > 0 and a["solid"] > 0 and a["elements"] == a["shell"] + a["solid"]
    # the solid side is the Block alone, as the run's solid path plans it
    from meshpipeline.engines import body_treatment as BT
    from meshpipeline.engines import mixed_run as MXR

    block = BT.solids_of(panels, 1.0)[3]
    rec, surface, diag = MXR.stage_region(block, tmp_path / "block")
    assert a["solid"] == int(MXR.region_plan(rec, surface, diag)["estimate"]["elements"])
    # every body solid - the check's sizing of the whole file - is many times the mix
    ws = _stage(_panels(), tmp_path / "all_solid")
    record, surface, diag_m = FD.measure_staged(ws)
    whole = int(FD.choose_plan(record, surface, diag_m, levers=[], ceiling_s=FD.ceiling_for(None))["estimate"]
                ["elements"])
    print("MEASURED mix", a["shell"], "+", a["solid"], "=", a["elements"], "; all solid", whole)
    assert whole > 5 * a["elements"], (whole, a)


def test_a_size_typed_on_a_mix_counts_both_halves_again(panels, tmp_path):
    from meshpipeline.engines import mesh_requirements as MR

    mix = {"shell": list(SHEETS), "solid": [BLOCK], "out": []}
    answer = {"stated_unit": "none", "element_kind": [], "other": [], "limits": [], "local": [],
              "sizes": [{"what": "global", "value": 10, "unit": "mm", "quote": "10 mm"}]}
    got, _dropped, _n = MR.check(json.dumps(answer), "10 mm")
    req = MR.requirements_of(MR.section("used", requirements=got))
    assert req
    sides = PC.mix_counts(panels, 1.0, mix, tmp_path / "mix", requirements=req)
    b, a = sides["before"], sides["after"]
    print("MEASURED before", b["elements"], "after 10 mm", a["elements"])
    assert a["shell_size_mm"] == pytest.approx(10.0, rel=0.05)
    assert a["shell"] < b["shell"]                             # 10 mm on the sheets: fewer plates than the rules' own


def _wire_mix(monkeypatch, panels, mix):
    from meshpipeline.application import geometry_check as GC

    monkeypatch.setattr(PC, "mix_of", lambda sid: mix)
    monkeypatch.setattr(GC, "read_check", lambda sid: {"source": {"x": 1}, "facts": {"scale_to_m": 0.001}})
    monkeypatch.setattr(PC, "_upload_cad", lambda stored, work: (panels, 1.0))


def test_the_reading_on_a_mix_is_costed_with_nothing_typed(monkeypatch, panels):
    """'I want this to be solid, everything else a shell' sets no size: the cost is still the mix's, never 'nothing to
    cost' (which left the all-solid count standing)."""
    from meshpipeline.agents.intake import plan_talk as PT
    from meshpipeline.engines import mesh_requirements as MR

    mix = {"shell": list(SHEETS), "solid": [BLOCK], "out": []}
    _wire_mix(monkeypatch, panels, mix)
    words = "I want this to be solid, everything else a shell"
    cost = PC.for_reading("s1", {"status": "none"}, [{"id": "n1", "text": words, "source": "chat"}],
                          asked=MR.section("none"))
    assert cost and cost["rule"] == PC.RULE_MIX, cost
    a = cost["after"]
    assert a["elements"] == a["plan"]["shell_elements"] + a["plan"]["solid_elements"] < 200_000
    line = PT.plan_facts_line(a["plan"])
    assert "quads" in line and "tetrahedra on the solid parts" in line
    assert "thin walls" not in line and "million" not in PT.count_words(a["elements"])


def test_the_checks_all_solid_numbers_are_never_said_for_a_mix(monkeypatch):
    from meshpipeline.application import fea_check as FC

    facts = {FC.PLAN_FACT_KEY: {"sized": True, "recommended": "full",
                                "full": {"elements": 8_300_000, "at_least": True, "minutes": 65}}}
    monkeypatch.setattr(FC, "confirmed_plan_choice", lambda sid: "")
    monkeypatch.setattr(FC, "_kept_plans", lambda sid: {"full": {"base_size_m": 0.005, "zones": [
        {"kind": "wall", "size_m": 0.001}]}})
    monkeypatch.setattr(PC, "mix_of", lambda sid: None)
    assert FC.planned_sizes("s1", facts)["planned"] == 8_300_000          # all solid: the check's own numbers
    monkeypatch.setattr(PC, "mix_of", lambda sid: {"shell": list(SHEETS), "solid": [BLOCK], "out": []})
    got = FC.planned_sizes("s1", facts)
    assert got["known"] is False and got["why"] == FC.SIZES_FOR_THE_MIX
    assert not any(k in got for k in ("elements", "planned", "time", "finest_mm", "finest_where"))


def test_the_treatments_said_on_the_card_make_the_mix(monkeypatch):
    from meshpipeline.application import model_spec as AMS

    ids = [*SHEETS, BLOCK]
    spec = {"version": 1, "bodies": {BLOCK: {"treatment": "solid"}, **{s: {"treatment": "shell"} for s in SHEETS}}}
    monkeypatch.setattr(AMS, "for_run", lambda sid: spec)
    monkeypatch.setattr(AMS, "body_ids", lambda sid: ids)
    assert PC.mix_of("s1") == {"shell": list(SHEETS), "solid": [BLOCK], "out": []}
    monkeypatch.setattr(AMS, "for_run", lambda sid: {"version": 1, "bodies": {BLOCK: {"treatment": "solid"}}})
    assert PC.mix_of("s1") is None                          # all solid: costed as before
    monkeypatch.setattr(AMS, "for_run", lambda sid: None)
    assert PC.mix_of("s1") is None


# ---------------------------------------------------------------------------------------------------------------------
# NOTE-48 on the plan and its count: a size at a place the part does not have sets nothing anywhere
# ---------------------------------------------------------------------------------------------------------------------

THREADS = "put 1 mm elements on the threads"


def test_a_size_at_threads_not_found_leaves_the_plan_and_its_count_as_they_were(monkeypatch, tmp_path):
    from tests.unit.engines.test_fea_driver import _stage
    from tests.unit.engines.test_fea_requirements import _ToolRouter

    from meshpipeline.application import part_matches as PM
    from meshpipeline.cad import part_words as PW
    from meshpipeline.contracts import decision_cache
    from meshpipeline.contracts import model_inference as llm
    from meshpipeline.contracts.model_inference import ModelRoundResult, ToolCallRequest
    from meshpipeline.engines import fea_ai as FA
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines import mesh_requirements as MR

    ws = _stage(fx.bracket(), tmp_path / "bracket")
    record, surface, diag = FD.measure_staged(ws)
    table, _faces_of, _shown = PW.table_of(record, surface)
    # the parts reader as on dev: the threads tied to the whole part as "the nearest there is"
    args = json.dumps({"phrases": [{"parts": ["Part_1"], "everything_else": False, "ask": "size", "min": 1, "max": 1,
                                    "unit": "mm", "piece": True, "quote": THREADS, "confidence": 0.8,
                                    "why": "the threads are a piece of the part"}], "words": []})
    unsure: list = []
    entries, dropped, _w = PW.check(args, table, THREADS, unsure)
    assert entries == [] and unsure and "threads" in dropped[0]
    section = {"status": "used", "entries": entries, "parts": table, "unsure": unsure}
    # the notes reader: a size at "the threads"
    answer = {"stated_unit": "none", "element_kind": [], "other": [], "limits": [], "sizes": [],
              "local": [{"where": "the threads", "what": "size", "value": 1, "unit": "mm", "quote": THREADS}]}
    monkeypatch.setattr(decision_cache, "recorded_answer", lambda *a, **k: None)
    monkeypatch.setattr(llm, "_router", _ToolRouter(ModelRoundResult(tool_calls=(ToolCallRequest(
        id="call_abcdef123", name=MR.TOOL, arguments=json.dumps(answer)),))))
    monkeypatch.setattr(FA, "FEA_AI", False)
    notes = [{"id": "n1", "text": THREADS, "source": "chat"}]
    asked, base = PM.read_fea_notes({"user_notes": notes, "user_id": "u1", "session_id": "s1"}, "s1")
    common = {"ai_state": {"user_id": "u1"}, "state": {"fea_plan_choice": ""}, "kept": {}, "key": ""}
    typed = PC.planned(record, surface, diag, section=section, asked=asked, user_notes=notes, **common)["side"]
    alone = PC.planned(record, surface, diag, section=None, asked=base, user_notes=[], **common)["side"]
    print("MEASURED threads", typed["elements"], "nothing typed", alone["elements"], typed["plan"])
    assert typed["plan"].get("base_mm") != pytest.approx(1.0)               # never "1 mm over the whole part"
    assert typed["plan"].get("finest_mm") != pytest.approx(1.0)
    assert typed["elements"] == pytest.approx(alone["elements"], rel=0.05)  # the count with nothing typed
