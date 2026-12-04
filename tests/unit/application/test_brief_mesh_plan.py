# Responsibility: Verify NOTE-xx's plan card rows (brief.mesh_plan): before Proceed the card says what the mesh is made
#       of, how fine and how many, every number from the plan the product holds - the stage's own sizing until a typed
#       ask is costed, then the costed plan, so a typed "2 mm, linear tets" or a typed count changes the card.
# Boundaries: one L bracket planned for real (gmsh + OCP, skipped without them; nothing is meshed) for the typed cases;
#       the rest pure over briefs and plans as dicts.
from __future__ import annotations

from tests.unit.engines import test_typed_count_honest as TC

from meshpipeline.application import plan_cost as PC
from meshpipeline.application.intake_brief import build_brief, mesh_plan_of
from meshpipeline.engines import fea_driver as FD
from meshpipeline.engines import fea_plan_options as PO
from meshpipeline.engines import mesh_requirements as MR

bracket = TC.bracket          # the fixture: one L bracket, staged and measured once

_KEYS = {"elements", "base_size_mm", "base_size_why", "finest_size_mm", "planned", "noun"}


class _Session:
    def __init__(self, **over):
        base = {"request_txt": "A static stress mesh of a small bracket, fixed at the holes. " * 3,
                "review_brief_txt": "", "purpose": "structural", "mesh_engine": "gmsh", "input_kind": "cad",
                "dimensionality": "3D", "requested_mesh_fidelity": None, "domain": "bracket", "intake_patches": [],
                "engine_params": {"element_order": 2}, "intake_submitted": False, "messages": [], "user_notes": []}
        base.update(over)
        for k, v in base.items():
            setattr(self, k, v)


def _costed(staged, text: str, asked=None) -> dict:
    """The checklist's reading with the cost of the typed words, as application/plan_cost keeps it on the view."""
    record, surface, diag, ai = staged
    _rec, plan, _f = PO.requirements_plan(record, surface, diag, asked=asked, part_sizes=None, ai=ai,
                                          target=FD.element_target(TC._notes(text), ai, asked))
    facts = PC.plan_facts(plan, asked)
    return {"status": "done", "rows": [], "cost": {"after": {"elements": facts["elements"], "plan": facts}}}


def _stage(staged) -> dict:
    """The stage's own sizing (fea_check.planned_sizes' fields) for the plan with nothing typed."""
    record, surface, diag, ai = staged
    plan = FD.choose_plan(record, surface, diag, ai=ai)
    facts = PC.plan_facts(plan)
    return {"known": True, "coarsest_mm": facts["base_mm"], "finest_mm": facts["finest_mm"],
            "planned": facts["elements"], "element_order": 2}


def test_a_typed_2_mm_linear_tets_changes_the_plan_card(bracket):
    """3 Dec, s03: "2 mm elements, linear tets" - the card must show the plan as it now stands, from the user."""
    before = build_brief(_Session(), stage_plan=_stage(bracket))["mesh_plan"]
    asked = MR.section("used", requirements={**MR.empty(), "sizes": {"global_mm": 2.0}, "rows": [
        {"id": "k1", "field": "linear", "asked": "linear elements", "from": "notes"}]})
    after = build_brief(_Session(), part_matches=_costed(bracket, "2 mm elements, linear tets", asked),
                        stage_plan=_stage(bracket))["mesh_plan"]
    assert set(before) <= _KEYS and set(after) <= _KEYS
    assert before["base_size_why"] == "our default" and before["base_size_mm"] > 2.0
    assert after["base_size_mm"] == 2.0 and after["base_size_why"] == "from you"
    assert after != before and after["noun"] == "elements" and after["planned"] > 0
    # the element is the plan's own (what the mesher is handed): the plan step says the linear ask is not applied
    assert after["elements"] in ("4-node tets", "10-node tets")


def test_a_typed_count_changes_planned(bracket):
    before = build_brief(_Session(), stage_plan=_stage(bracket))["mesh_plan"]
    after = build_brief(_Session(), part_matches=_costed(bracket, "about 300k elements"),
                        stage_plan=_stage(bracket))["mesh_plan"]
    assert before["planned"] < 100_000
    assert abs(after["planned"] / 300_000 - 1.0) <= 0.10
    assert after["base_size_why"] == "from you" and after["base_size_mm"] < before["base_size_mm"]


def test_the_stage_plan_alone_fills_the_card_with_our_defaults():
    got = mesh_plan_of({"purpose": "structural"}, None, {"known": True, "coarsest_mm": 7.62, "finest_mm": 0.6,
                                                         "planned": 213_000, "element_order": 2})
    assert got == {"noun": "elements", "elements": "10-node tets", "base_size_mm": 7.62,
                   "base_size_why": "our default", "finest_size_mm": 0.6, "planned": 213_000}
    # nothing held yet: no card rows, never a made-up number
    assert mesh_plan_of({"purpose": "structural"}, None, {"known": False}) is None


def test_the_edges_size_is_the_finest_on_the_card():
    facts = {"elements": 497_154, "element": "10-node (quadratic) tetrahedra", "base_mm": 10.8, "finest_mm": 0.67,
             "edges_mm": [0.36, 0.5], "from_you": ["count", "edges"]}
    got = mesh_plan_of({"purpose": "structural"}, {"cost": {"after": {"elements": 497_154, "plan": facts}}})
    assert got["finest_size_mm"] == 0.36 and got["planned"] == 497_154 and got["base_size_why"] == "from you"


def test_a_shell_says_its_plates_never_the_solid_plans_sizes():
    from meshpipeline.application.shell_check import CARD_LABELS
    shell = {"purpose": "structural", "mesh_as": CARD_LABELS["shell"]}
    stage = {"known": True, "coarsest_mm": 7.0, "planned": 90_000, "element_order": 2}
    assert mesh_plan_of(shell, None, stage) == {"elements": "4-node quads, a few triangles", "noun": "shell elements"}
    assert mesh_plan_of(shell, None, stage, triangles=True)["elements"] == "3-node triangles"
    assert mesh_plan_of({"purpose": "structural", "mesh_as": CARD_LABELS["mixed"]})["noun"] == "elements"


def test_a_flow_mesh_says_cells_and_no_number():
    assert mesh_plan_of({"purpose": "internal_cfd", "engine": "snappy"}) == {"elements": "hex-dominant cells",
                                                                             "noun": "cells"}
    b = build_brief(_Session(purpose="external_cfd", mesh_engine="cfmesh", engine_params={}))
    assert b["mesh_plan"] == {"elements": "hex-dominant cells", "noun": "cells"}


# NOTE-xx: a shell's count is the shell plan's own, by the one function the check card and the shell mesh count with
# (engines/gmsh/shell_adapter.planned_elements on shell_check.plan_inputs_of) - never the solid planner's

def _shell_counts(monkeypatch, typed_mm=3.0):
    """The shell plan's function as the part check shares it: 548 elements with nothing typed, 2,114 at 3 mm."""
    from meshpipeline.application import shell_check as SC
    from meshpipeline.engines.gmsh import shell_adapter as SA
    seen: list = []

    def planned_elements(inputs, *, requirements=None, target=None):
        seen.append((inputs, requirements, target))
        g = ((requirements or {}).get("sizes") or {}).get("global_mm")
        return ({"elements": 2114, "size_mm": g, "user_size": True} if g == typed_mm
                else {"elements": 548, "size_mm": None, "user_size": False})
    monkeypatch.setattr(SC, "plan_inputs_of", lambda _sid: {"version": 1}, raising=False)
    monkeypatch.setattr(SA, "planned_elements", planned_elements, raising=False)
    return seen


def test_a_size_typed_on_a_shell_says_the_shell_plans_count(monkeypatch):
    """A shell bracket, 3 Dec: 548 elements at the default size, 2,114 at 3 mm; the plan step said 132,103 (the
    solid's)."""
    from meshpipeline.agents.intake import plan_talk as PT
    from meshpipeline.application.shell_check import CARD_LABELS
    seen = _shell_counts(monkeypatch)
    asked = MR.section("used", requirements={**MR.empty(), "sizes": {**MR.empty()["sizes"], "global_mm": 3.0}})
    solid = {"rule": PC.RULE, "before": {"elements": 120_000}, "after": {"elements": 132_103}, "factor": 1.1,
             "bigger_machine": False, "floor": False, "ai_args": "", "seconds": 1.0}
    got = PC.shell_side(solid, "s1", asked=asked, user_notes=[])
    assert got["before"] == {"elements": 548} and got["after"]["elements"] == 2114 and seen
    assert got["after"]["plan"]["base_mm"] == 3.0 and got["after"]["plan"]["from_you"] == ["sizes"]
    line = PT.cost_line(got)
    assert line.startswith("That takes it from about 550 to about 2,100 elements.") and "132" not in line
    assert "about 3 mm in the body of the part" in line
    shell = {"purpose": "structural", "mesh_as": CARD_LABELS["shell"]}
    card = mesh_plan_of(shell, {"cost": got})
    assert card == {"elements": "4-node quads, a few triangles", "noun": "shell elements", "planned": 2114,
                    "base_size_mm": 3.0, "base_size_why": "from you"}
    # nothing typed yet: the same function's count, from the stage
    assert mesh_plan_of(shell, None, {"known": True, "planned": 132_103,
                                      "shell": PC.shell_planned("s1")})["planned"] == 548


def test_a_shell_with_no_shell_count_says_no_count_never_the_solids(monkeypatch):
    from meshpipeline.agents.intake import plan_talk as PT
    from meshpipeline.application import part_matches as PMX
    from meshpipeline.application import shell_check as SC
    monkeypatch.setattr(SC, "plan_inputs_of", lambda _sid: None, raising=False)
    asked = MR.section("used", requirements=MR.empty(), not_applied=["two rows of elements around every hole"])
    got = PC.shell_side({"before": {"elements": 120_000}, "after": {"elements": 132_103}}, "s1", asked=asked,
                        user_notes=[])
    assert got["before"] is None and got["after"]["elements"] == 0
    line = PT.cost_line(got)
    # (CHAT-new1: what no setting matches is said in the reply to the message itself, never again in this line)
    assert "elements." not in line and "two rows of elements around every hole" not in line
    assert PMX.with_cost({"status": "done", "rows": []}, got)["cost"] == got
