"""AIPLAN-1..4: the model writes the layout plan - validation against the draft, the review's changes, keep-best and
the loop's budget and fallbacks (no meshing: the mesher and the measures are stand-ins)."""
from __future__ import annotations

import asyncio
import json

import pytest

from meshpipeline.contracts.model_inference import ModelRoundResult, ProviderAttemptInfo, ToolCallRequest
from meshpipeline.engines import shell_ai_plan as AP

DRAFT = {
    "version": 1, "mm_per_unit": 1.0,
    "faces": [
        {"id": "F1", "kind": "plane", "area_mm2": 5000.0, "four_sided": False, "sides_mm": None,
         "edges": ["E1", "E2"], "at": [0, 0, 0], "default": {"size_mm": 5.0, "mapped": False}},
        {"id": "F2", "kind": "cylinder", "area_mm2": 400.0, "four_sided": True, "sides_mm": [100, 4, 100, 4],
         "edges": ["E3", "E4", "E5", "E6"], "at": [0, 50, 0], "default": {"size_mm": 2.0, "mapped": True}},
        {"id": "F3", "kind": "plane", "area_mm2": 2000.0, "four_sided": True, "sides_mm": [100, 20, 100, 20],
         "edges": ["E5", "E7", "E8", "E9"], "at": [0, 60, 0], "default": {"size_mm": 5.0, "mapped": False}}],
    "edges": [{"id": f"E{k}", "kind": "line", "length_mm": 10.0, "faces": ["F1"], "free": False, "at": [k, 0, 0],
               "default": {"count": 4}} for k in range(1, 12)],
    "holes": [
        {"id": "H1", "face": "F1", "shape": "round", "diameter_mm": 8.0, "edges": ["E10"], "to_edge_mm": 10.0,
         "to_hole_mm": 3.0, "to_line_mm": 20.0, "at": [10, 10, 0],
         "default": {"rings": 1, "ring_mm": 3.0, "count": 12}},
        {"id": "H2", "face": "F1", "shape": "round", "diameter_mm": 8.0, "edges": ["E11"], "to_edge_mm": 10.0,
         "to_hole_mm": 3.0, "to_line_mm": 20.0, "at": [21, 10, 0], "default": {"rings": 0, "why": "too close"}}],
    "strips": [{"id": "F2", "long": ["E3", "E5"], "ends": ["E4", "E6"], "width_mm": 4.0, "length_mm": 100.0,
                "turn_deg": 90.0, "at": [0, 50, 0], "default": {"rows": 2}}],
}


def _reply(name: str, args: dict) -> ModelRoundResult:
    return ModelRoundResult(tool_calls=(ToolCallRequest("call_1", name, json.dumps(args)),),
                            provider=ProviderAttemptInfo(attempts=1, provider="x", model="m"),
                            input_tokens=1000, output_tokens=100)


def test_entries_are_checked_against_the_draft():
    raw = [{"id": "h1", "rings": 2, "ring_mm": 4.0, "count": 15, "reason": "bolt hole"},
           {"id": "H9", "rings": 1, "reason": "invented"},
           {"id": "F2", "rows": 3, "reason": "fillet turns 90 deg"},
           {"id": "F1", "rows": 3, "reason": "not a strip"},
           {"id": "E5", "rows": 4, "count": 30, "reason": "long edge of the strip, and its count"},
           {"id": "E7", "rows": 2, "reason": "not a long edge"},
           {"id": "F3", "mapped": True, "size_mm": 4.0, "reason": "panel"},
           {"id": "F1", "mapped": True, "reason": "not four-sided"},
           {"id": "H1", "rings": 9, "reason": "too many"},
           {"id": "F3", "size_mm": 500.0, "reason": "far too big"},
           "not an object"]
    entries, dropped = AP.validate_entries(raw, DRAFT)
    plan, reasons = AP.apply_entries(None, entries)
    assert plan["holes"] == {"H1": {"rings": 2, "ring_mm": 4.0, "count": 16}}
    assert plan["strips"] == {"F2": {"rows": 3}, "E5": {"rows": 4}}
    assert plan["sides"] == {"E5": {"count": 30}}
    assert plan["faces"] == {"F3": {"mapped": True, "size_mm": 4.0}}
    text = " | ".join(dropped)
    for bit in ("H9: unknown id", "F1 rows: F1 is not a strip", "E7 rows: not a long edge",
                "F1 mapped: the face is not four-sided", "H1 rings 9", "F3 size_mm 500", "count 15: made 16",
                "not an object"):
        assert bit in text, bit
    assert reasons["holes H1"] == "bolt hole"    # (the later H1 entry set nothing: its one field was out of range)


def test_a_review_drop_brings_the_draft_back():
    plan = {"holes": {"H1": {"rings": 2}}, "strips": {"F2": {"rows": 3}}, "sides": {}, "faces": {}}
    entries, dropped = AP.validate_entries([{"id": "H1", "drop": True, "reason": "ring did not fit"},
                                            {"id": "F2", "rows": 4, "reason": "more rows"}], DRAFT, allow_drop=True)
    new, _r = AP.apply_entries(plan, entries)
    assert not dropped and new["holes"] == {} and new["strips"] == {"F2": {"rows": 4}}
    assert plan["holes"] == {"H1": {"rings": 2}}       # the old plan is not changed in place
    # drop is not allowed in the first plan
    entries, _d = AP.validate_entries([{"id": "H1", "drop": True, "reason": "x"}], DRAFT)
    assert entries == []


def test_table_names_every_hole_strip_and_four_sided_edge():
    t = AP.table_text(DRAFT)
    for bit in ("- H1 round 8.0 mm in F1", "draft: 1 ring(s) 3.0 mm wide, 12 round", "no washer (too close)",
                "- F2 4.0 mm wide x 100 mm long, turns 90 deg; long sides E3,E5", "draft: 2 rows",
                "- F3 plane 2000 mm2, four-sided 100/20/100/20 mm", "- E7 line"):
        assert bit in t, bit
    assert "- E1 line" not in t        # an edge of a face that is not four-sided is not listed


def test_close_holes_are_one_group():
    gs = AP.feature_groups(DRAFT, 5.0)
    assert any(set(g["ids"]) >= {"H1", "H2"} for g in gs)


M0 = {"elements": 1000, "trias": 20, "knots": 30, "knot_groups": 8, "past": 0, "size_jumps": 10, "holes": 2,
      "holes_without_rings": ["H2"]}


def _m(**kw):
    return {**M0, **kw}


def test_keep_best_never_worse_than_no_plan():
    base = {"label": "no plan", "measures": M0}
    # better look but more past Nastran's limits: not kept
    got, _w = AP.keep_best(base, [{"label": "plan 1", "measures": _m(past=1, trias=0), "verdict": "better",
                                   "good": True}])
    assert got["label"] == "no plan"
    # a hole lost its rings: not kept
    got, _w = AP.keep_best(base, [{"label": "plan 1", "measures": _m(holes_without_rings=["H1", "H2"], trias=0),
                                   "verdict": "better", "good": True}])
    assert got["label"] == "no plan"
    # the look says worse: not kept, even with better figures
    got, _w = AP.keep_best(base, [{"label": "plan 1", "measures": _m(trias=0), "verdict": "worse", "good": False}])
    assert got["label"] == "no plan"
    # "same" with better figures is kept; "same" with the same figures is not
    got, _w = AP.keep_best(base, [{"label": "plan 1", "measures": _m(trias=5), "verdict": "same", "good": False}])
    assert got["label"] == "plan 1"
    got, _w = AP.keep_best(base, [{"label": "plan 1", "measures": M0, "verdict": "same", "good": False}])
    assert got["label"] == "no plan"
    # better + good wins over better alone, then the figures
    got, why = AP.keep_best(base, [
        {"label": "plan 1", "measures": _m(trias=2), "verdict": "better", "good": False},
        {"label": "plan 2", "measures": _m(trias=10), "verdict": "better", "good": True},
        {"label": "plan 3", "measures": _m(trias=12), "verdict": "better", "good": True}])
    assert got["label"] == "plan 2" and "good by eye" in why
    # better look but far worse figures: not kept
    got, _w = AP.keep_best(base, [{"label": "plan 1", "measures": _m(knots=200), "verdict": "better", "good": True}])
    assert got["label"] == "no plan"


class Model:
    """A stand-in model: answers write_plan and review from scripts; None = no answer."""

    def __init__(self, plan: dict | None, reviews: list[dict | None]):
        self.plan, self.reviews, self.calls = plan, list(reviews), []

    async def __call__(self, messages, tools, job_id="", user_id=""):
        name = tools[0]["function"]["name"]
        self.calls.append((name, messages))
        if name == "write_plan":
            return _reply(name, self.plan) if self.plan is not None else ModelRoundResult(failure_marker="down")
        r = self.reviews.pop(0) if self.reviews else None
        return _reply(name, r) if r is not None else ModelRoundResult(failure_marker="down")


@pytest.fixture
def loop(monkeypatch):
    """run() with the draft, CAD, pictures and measures stood in; mesh_fn records the plans it is given and the
    measures follow a script (by plan rows wished on F2)."""
    from meshpipeline.engines.gmsh import shell_layout as SL
    from meshpipeline.engines.gmsh import shell_region_tools as RT
    monkeypatch.setattr(SL, "describe_layout", lambda *a, **k: DRAFT)
    monkeypatch.setattr(RT, "MidSurface", lambda brep: None)
    import meshpipeline.engines.shell_ai_pictures as P
    monkeypatch.setattr(P, "cad_display", lambda cad: None)
    figures = {None: M0, 2: _m(trias=10, knots=12), 3: _m(trias=2, knots=4), 4: _m(trias=30)}
    monkeypatch.setattr(AP, "measure", lambda mesh, cad=None, draft=None: (figures[mesh], []))
    seen: list = []

    def mesh_fn(plan):
        seen.append(plan)
        rows = ((plan or {}).get("strips") or {}).get("F2", {}).get("rows") if plan else None
        return rows, {"layout": {"entries": [{"kind": "strips", "id": "F2", "field": "rows", "wanted": rows,
                                              "got": rows, "status": "met"}]} if plan else {}}

    return mesh_fn, seen


def _run(mesh_fn, model, **kw):
    return asyncio.run(AP.run(mesh_fn=mesh_fn, brep="x.brep", record={}, requirements=None, user_words="",
                              geometry="g1", call=model, **kw))


PLAN = {"entries": [{"id": "F2", "rows": 2, "reason": "draft rows"}, {"id": "H1", "rings": 2, "reason": "bolt"}],
        "summary": "two rows on the fillet"}


def test_loop_revises_and_keeps_the_best(loop):
    mesh_fn, seen = loop
    model = Model(PLAN, [
        {"verdict": "better", "good": False, "reason": "fewer triangles", "entries": [
            {"id": "F2", "rows": 3, "reason": "a third row"}]},
        {"verdict": "better", "good": True, "reason": "clean rows", "entries": [
            {"id": "F2", "rows": 4, "reason": "try four"}]},
        {"verdict": "worse", "good": False, "reason": "triangles came back", "entries": []}])
    res = _run(mesh_fn, model)
    assert [p and p["strips"]["F2"]["rows"] for p in seen] == [None, 2, 3, 4]
    assert res.kept == "plan 2" and res.mesh == 3 and res.plan["strips"]["F2"] == {"rows": 3}
    assert [c[0] for c in model.calls] == ["write_plan", "review", "review", "review"]
    last = model.calls[-1][1][1]["content"][0]["text"]
    assert "This is the last look" in last and "THE MESHER'S REPORT" in last
    assert res.log["model"]["asked"] == 4 and res.log["cost_usd"] is not None


def test_loop_stops_when_no_change_and_on_budget(loop):
    mesh_fn, seen = loop
    model = Model(PLAN, [{"verdict": "better", "good": True, "reason": "fine", "entries": []}])
    res = _run(mesh_fn, model)
    assert res.kept == "plan 1" and res.log["stop"] == "the model asked for no new change"
    seen.clear()
    model = Model(PLAN, [{"verdict": "better", "good": True, "reason": "x", "entries": [
        {"id": "F2", "rows": 3, "reason": "x"}]}] * 3)
    res = _run(mesh_fn, model, settings=AP.PlanSettings(max_calls=2))
    # the plan, then one look that is the last (no call left to look at a second mesh, so none is made)
    assert len(model.calls) == 2 and res.log["stop"] == "rounds done" and len(seen) == 2
    assert "This is the last look" in model.calls[-1][1][1]["content"][0]["text"]
    assert res.kept == "plan 1"


def test_loop_falls_back_to_no_plan(loop, monkeypatch):
    mesh_fn, seen = loop
    res = _run(mesh_fn, Model(None, []))
    assert res.kept == "no plan" and res.plan is None and "no usable plan" in res.log["stop"]
    # a look that fails: the plan mesh is not kept on no word
    res = _run(mesh_fn, Model(PLAN, [None]))
    assert res.kept == "no plan" and res.log["stop"] == "the model's look failed"
    # anything raising inside: the no-plan mesh, said

    def boom(*a, **k):
        raise RuntimeError("draft broke")
    from meshpipeline.engines.gmsh import shell_layout as SL
    monkeypatch.setattr(SL, "describe_layout", boom)
    res = _run(mesh_fn, Model(PLAN, []))
    assert res.kept == "no plan" and res.mesh is None and "draft broke" in res.log["stop"]


def test_a_failed_plan_mesh_keeps_the_best_so_far(loop):
    mesh_fn, seen = loop

    def flaky(plan):
        if plan and plan["strips"]["F2"]["rows"] == 3:
            raise RuntimeError("gmsh fell over")
        return mesh_fn(plan)
    model = Model(PLAN, [{"verdict": "better", "good": True, "reason": "x", "entries": [
        {"id": "F2", "rows": 3, "reason": "x"}]}])
    res = _run(flaky, model)
    assert res.kept == "plan 1" and res.log["stop"] == "plan 2 could not be meshed"


def test_report_says_when_the_plans_mesh_was_set_aside():
    from meshpipeline.engines.gmsh import shell_adapter as SA

    judge = {"kept": "#435's steps", "candidates": [
        {"mesh": "with the feature steps", "plan_met": 73, "invalid": 0, "solver_past": 0, "outer_past": 2,
         "outer_fields": {"min_edge_mm": 2}},
        {"mesh": "#435's steps", "plan_met": 14, "invalid": 0, "solver_past": 0, "outer_past": 0}]}
    aside = SA._plan_set_aside(judge)
    assert aside["plan_met"] == 73 and aside["kept_met"] == 14
    assert "2 elements past the user's outer limits (min_edge_mm: 2)" in aside["why"]
    text = AP.report_text({"entries": [{"kind": "holes", "id": "H1", "field": "rings", "status": "changed",
                                        "wanted": 1, "got": 0, "why": "the mesher's own steps set another"}],
                           "set_aside": aside})
    assert text.startswith("NOTE - the plan's own mesh was NOT kept")
    # the kept mesh keeps the most wishes: nothing to say
    judge["kept"] = "with the feature steps"
    assert SA._plan_set_aside(judge) is None
