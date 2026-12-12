"""AILOOP-5..7: the fix loop with fake region tools (a pre-made better or worse patch) and a scripted model."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field

import numpy as np
from tests.unit.engines.test_shell_ai_find import grid

from meshpipeline.contracts.model_inference import ModelRoundResult, ProviderAttemptInfo, ToolCallRequest
from meshpipeline.engines import shell_ai_find as F
from meshpipeline.engines import shell_ai_loop as L

BAD = grid(split={(4, 4), (4, 5)})
CLEAN = grid()
WORSE = grid(split={(4, 4), (4, 5), (5, 4), (5, 5), (3, 4)})


@dataclass
class Res:
    ok: bool
    mesh: object
    touched: list = field(default_factory=list)
    frozen_ok: bool = True
    on_cad_gap_mm: float | None = None
    note: str = ""
    before: dict = field(default_factory=dict)
    after: dict = field(default_factory=dict)
    regions: list = field(default_factory=list)


def _near(mesh, x0=6.0, x1=12.0, y0=6.0, y1=14.0) -> list[int]:
    C = F.element_geometry(mesh, F.conn_of(mesh))[0]
    return [e for e in range(len(C)) if x0 <= C[e][0] <= x1 and y0 <= C[e][1] <= y1]


class FakeTools:
    """remesh_free hands back a pre-made patch: the clean grid (better) or more triangles (worse)."""

    def __init__(self, patch):
        self.patch = patch
        self.calls = []
        self.menu = {"remesh_free": {"description": "refill", "args": {
                         "region": {"type": "Region"}, "size_mm": {"type": "float | None", "default": None,
                                                                   "range": "> 0"}}},
                     "remesh_rows": {"description": "rows", "args": {"region": {"type": "Region"}}}}

    def apply(self, mesh, cad, name, args):
        self.calls.append((name, sorted(args.get("region") or ())))
        if name not in self.menu or self.patch is None:
            return Res(False, mesh, note="not built yet")
        return Res(True, self.patch, touched=_near(self.patch))

    def region_from_elements(self, ids):
        return frozenset(int(e) for e in ids)

    def region_from_box(self, mesh, c, u, hu, hv):
        return frozenset()


def _reply(name: str, args: dict) -> ModelRoundResult:
    return ModelRoundResult(tool_calls=(ToolCallRequest("call_1", name, json.dumps(args)),),
                            provider=ProviderAttemptInfo(attempts=1, provider="x", model="m"),
                            input_tokens=10, output_tokens=5)


class Model:
    def __init__(self, decide: dict | None, judge: str | None = "better"):
        self.decide, self.judge = decide, judge
        self.seen: list[list] = []

    async def __call__(self, *, messages, tools, job_id="", user_id=""):
        self.seen.append(messages)
        name = tools[0]["function"]["name"]
        if name == "plan":
            return _reply("plan", {"problems": [{"kind": "panel", "labels": ["R1"], "what": "triangles in a panel"}],
                                   "order": ["R1", "R9"], "summary": "One tangle."})
        if name == "decide":
            if self.decide is None:
                raise RuntimeError("down")
            return _reply("decide", self.decide)
        if self.judge is None:
            raise RuntimeError("down")
        return _reply("judge", {"verdict": self.judge, "reason": "rows are cleaner"})


FIX = {"verdict": "fix", "tool": "remesh_free", "args": {"size_mm": 2.0}, "reason": "refill the knot", "sure": True}


def _run(tools, model, mesh=BAD, **kw):
    s = L.LoopSettings(budget_s=kw.pop("budget_s", 60.0), keep_pictures=False, overview=kw.pop("overview", False),
                       examples=False, stall_s=kw.pop("stall_s", 0.0), stall_per_element_s=0.0,
                       panel_areas=kw.pop("panel_areas", False))   # (mechanics on box areas; panels below)
    return asyncio.run(L.run(mesh, None, geometry="ab" * 12, settings=s, toolbox=tools, call=model, **kw))


def test_a_better_patch_that_looks_better_is_kept():
    r = _run(FakeTools(CLEAN), Model(FIX, "better"))
    assert r.kept == 1 and r.stop == "nothing is flagged"
    assert len(r.mesh.trias) == 0
    ev = r.log["events"][0]
    assert ev["outcome"] == "kept" and ev["checks"]["ok"] and ev["second_look"]["verdict"] == "better"
    assert any(d["rule"] == "AILOOP-5" and d["source"] == "ai-lever" for d in r.log["decisions"])
    assert r.log["before"]["trias"] == 4 and r.log["after"]["trias"] == 0


def test_a_worse_patch_is_undone_and_the_next_attempt_is_told_why():
    tools, model = FakeTools(WORSE), Model(FIX, "better")
    r = _run(tools, model)
    assert r.kept == 0 and r.mesh is BAD
    # the same try asked again is not run, and the area is set aside (no wasted tool call)
    assert [e["outcome"] for e in r.log["events"]] == ["undone", "not run"] and len(tools.calls) == 1
    why0 = r.log["events"][0]["why"]          # (AILOOP-12: a panel left less regular is refused before the measures)
    assert "did not measure better" in why0 or "regular nodes" in why0
    second = model.seen[1][1]["content"][0]["text"]
    assert "Already tried on this area" in second and ("did not measure better" in second or "regular nodes" in second)


def test_an_edit_that_looks_worse_is_undone():
    r = _run(FakeTools(CLEAN), Model(FIX, "worse"))
    assert r.kept == 0 and r.mesh is BAD
    assert r.log["events"][0]["outcome"] == "undone" and "looked worse" in r.log["events"][0]["why"]


def test_model_down_uses_the_code_choice_and_keeps_nothing_unseen():
    tools = FakeTools(CLEAN)
    r = _run(tools, Model(None, None))
    assert tools.calls[0][0] == "remesh_rows"            # the flagged area of a grid is four-sided
    assert r.log["events"][0]["decision"]["source"] == "fallback"
    assert r.kept == 0 and r.mesh is BAD and "no second look" in r.log["events"][0]["why"]


def test_measures_better_but_looks_the_same_is_undone():
    r = _run(FakeTools(CLEAN), Model(FIX, "same"))
    assert r.kept == 0 and r.mesh is BAD
    assert "measured better but looked same" in r.log["events"][0]["why"]


def test_the_cost_guard_stops_the_loop_and_keeps_the_best_mesh(monkeypatch):
    from meshpipeline.engines import shell_ai_decide as D
    monkeypatch.setattr(D, "round_estimate_usd", lambda m, r: 1.0)
    s = L.LoopSettings(budget_s=60.0, keep_pictures=False, overview=False, examples=False, stall_s=0.0,
                       cost_usd=1.5, panel_areas=False)
    r = asyncio.run(L.run(BAD, None, geometry="ab" * 12, settings=s, toolbox=FakeTools(CLEAN), call=Model(FIX)))
    assert r.stop.startswith("cost guard") and r.kept == 1 and len(r.mesh.trias) == 0
    assert r.usage.as_dict()["guard_usd"] == 2.0


def test_the_guard_estimate_is_the_same_for_a_round_and_its_replay():
    from meshpipeline.engines import shell_ai_decide as D
    png = D._image(b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + (800).to_bytes(4, "big") + (600).to_bytes(4, "big")
                   + b"\x08\x02\x00\x00\x00")
    msgs = [{"role": "system", "content": "x" * 4000}, {"role": "user", "content": [{"type": "text", "text": "y" * 400},
                                                                                   png]}]
    live = ModelRoundResult(tool_calls=(ToolCallRequest("c", "judge", '{"verdict": "better"}'),),
                            provider=ProviderAttemptInfo(attempts=1, provider="anthropic", model="claude-opus-5-5"),
                            input_tokens=5000, output_tokens=900)
    replay = ModelRoundResult(tool_calls=live.tool_calls,
                              provider=ProviderAttemptInfo(attempts=0, provider="anthropic", model="claude-opus-5-5"))
    a, b = D.round_estimate_usd(msgs, live), D.round_estimate_usd(msgs, replay)
    assert a == b and 0.0 < a < 0.1
    assert abs(D._image_tokens(800, 600) - 640.0) < 1e-6


def test_a_refused_tool_is_an_undo_never_fatal():
    r = _run(FakeTools(None), Model(FIX, "better"))
    assert r.kept == 0 and r.mesh is BAD
    assert "did not act" in r.log["events"][0]["why"]
    assert r.stop.startswith("every flagged area was tried")


def test_ok_verdict_leaves_the_area():
    r = _run(FakeTools(CLEAN), Model({"verdict": "ok", "reason": "a real feature", "sure": True}))
    assert r.kept == 0 and r.log["events"][0]["outcome"] == "left as it is"


def test_the_time_budget_stops_the_loop():
    t = iter([0.0, 100.0, 200.0, 300.0])
    s = L.LoopSettings(budget_s=50.0, keep_pictures=False, overview=False, examples=False)
    r = asyncio.run(L.run(BAD, None, geometry="ab" * 12, settings=s, toolbox=FakeTools(CLEAN),
                          call=Model(FIX), clock=lambda: next(t)))
    assert r.stop == "time budget spent" and r.kept == 0 and not r.log["events"]


def test_a_second_run_replays_every_decision_and_gives_the_same_mesh(tmp_path):
    """Through the product's decision cache: run 2 asks the model nothing and ends on the identical mesh."""
    from meshpipeline.contracts import model_inference as mi
    from meshpipeline.contracts.decision_cache import CachingModelRouter, MemoryDecisions

    inner_model = Model(FIX, "better")

    class Inner:
        async def call_reviewer_with_tools(self, messages, tools, job_id="", user_id="", parallel_tool_calls=None,
                                           on_reasoning=None):
            return await inner_model(messages=messages, tools=tools)

    saved = mi._router
    try:
        mi.set_model_router(CachingModelRouter(Inner(), model_of=lambda s: "m", store=MemoryDecisions(),
                                               mode="reuse"))
        r1 = _run(FakeTools(CLEAN), None, user_id="u1", out_dir=tmp_path / "a")
        n1 = len(inner_model.seen)
        r2 = _run(FakeTools(CLEAN), None, user_id="u1", out_dir=tmp_path / "b")
    finally:
        mi._router = saved
    assert n1 == 2 and len(inner_model.seen) == 2           # decide + judge once, then nothing
    assert r2.usage.asked == 0 and r2.usage.replayed == 2
    assert np.array_equal(r1.mesh.xyz, r2.mesh.xyz) and np.array_equal(r1.mesh.quads, r2.mesh.quads)
    assert (tmp_path / "a" / "ai_loop_log.json").exists()


def test_the_hook_is_off_by_default_and_never_costs_the_mesh(tmp_path, monkeypatch):
    rec: dict = {}
    assert L.HOOK_ON is False
    assert L.after_mesh(BAD, tmp_path, None, rec) is BAD and rec == {}
    monkeypatch.setattr(L, "HOOK_ON", True)
    monkeypatch.setattr(L, "run", None)                  # a broken loop: the mesh still comes back
    assert L.after_mesh(BAD, tmp_path, None, rec) is BAD and rec["ai_loop"]["ran"] is False


def test_every_shell_route_passes_the_hook():
    """A solid file's shell (shell_run) and a surface file's or a mid-surface's (surface_run) both hand the finished
    mesh to the hook before its parts are named and its files written."""
    import inspect

    from meshpipeline.engines import shell_run, surface_run
    for mod in (shell_run, surface_run):
        src = inspect.getsource(mod)
        assert src.count("AIL.after_mesh(mesh, out, requirements, rec)") == 1, mod.__name__
        assert src.index("AIL.after_mesh(") < src.rindex("name_parts(mesh, ws)"), mod.__name__


def test_the_hook_budget_keeps_time_for_writing(monkeypatch):
    monkeypatch.setenv("HEXERA_SHELL_RUN_END", "1000")
    assert L.hook_budget_s(now=900.0) == 40.0
    assert L.hook_budget_s(now=990.0) == 0.0
    monkeypatch.delenv("HEXERA_SHELL_RUN_END")
    assert L.hook_budget_s() == L.HOOK_BUDGET_S


def test_a_model_defect_is_sent_back_and_costs_no_tool():
    tools = FakeTools(CLEAN)
    r = _run(tools, Model({"verdict": "model_defect", "defect": "a tear along the rib", "reason": "slit", "sure": True}))
    assert tools.calls == [] and r.kept == 0
    assert r.log["send_back"][0]["defect"] == "a tear along the rib"
    assert r.log["events"][0]["outcome"] == "sent back to the mid-surface stage"


def test_a_wanted_tool_is_logged():
    tools = FakeTools(CLEAN)
    r = _run(tools, Model({"verdict": "need_tool", "wanted": "one row along the strip", "reason": "x", "sure": True}))
    assert tools.calls == [] and r.log["wanted_tools"][0]["wanted"] == "one row along the strip"


def test_the_overview_plan_is_kept_and_handed_to_each_decision():
    model = Model(FIX, "better")
    r = _run(FakeTools(CLEAN), model, overview=True)
    assert r.log["plan"]["order"] == ["R1"] and r.log["plan"]["problems"][0]["labels"] == ["R1"]
    decide_text = model.seen[1][1]["content"][0]["text"]
    assert "The plan for the whole part: One tangle." in decide_text
    assert r.kept == 1


class SlowTools(FakeTools):
    def apply(self, mesh, cad, name, args):
        import time
        time.sleep(30)
        return super().apply(mesh, cad, name, args)


def test_a_stalled_tool_is_stopped_and_undone():
    r = _run(SlowTools(CLEAN), Model(FIX, "better"), stall_s=1.0)
    ev = r.log["events"][0]
    assert ev["outcome"] == "undone" and "stalled" in ev["why"] and r.kept == 0


def test_a_guarded_tool_call_returns_the_tools_answer():
    got = L.guarded_apply(FakeTools(CLEAN), BAD, None, "remesh_free", {"region": frozenset({1})}, 20.0)
    assert got.ok and got.mesh.n_elements == CLEAN.n_elements


def _nothing() -> None:
    pass


class ChildTools(FakeTools):
    """A tool that runs part of its work in a child process of its own, as the gmsh fills do."""

    def apply(self, mesh, cad, name, args):
        import multiprocessing as mp
        p = mp.get_context("fork").Process(target=_nothing)
        p.start()
        p.join()
        return super().apply(mesh, cad, name, args)


def test_a_guarded_tool_may_start_its_own_child_process():
    got = L.guarded_apply(ChildTools(CLEAN), BAD, None, "remesh_free", {"region": frozenset({1})}, 20.0)
    assert got.ok and got.mesh.n_elements == CLEAN.n_elements


def test_the_menu_offers_resplit_and_cross_features_with_when_to_use():
    from types import SimpleNamespace

    from meshpipeline.engines import shell_ai_decide as D
    tools = {"remesh_rows": {"description": "rows", "run": None, "args": {
        "region": {"type": "Region"}, "corners": {"type": "list[int] | None", "default": None},
        "may_resplit_side": {"type": "int | [x, y, z] | \"any\" | \"long\" | None", "default": None},
        "cross_features": {"type": "bool", "default": False}}}}
    menu = L.menu_of(tools)
    args = menu["remesh_rows"]["args"]
    assert "corners" not in args and "use_when" in args["cross_features"] and "use_when" in args["may_resplit_side"]
    assert menu["remesh_rows"]["use_when"]
    reg = SimpleNamespace(half_u_mm=10.0, half_v_mm=5.0, centre=[0.0, 0.0, 0.0], four_sided=True)
    for side, want in ((0, 0), (3, 3), ("long", "long"), ([1.0, 2.0, 3.0], [1.0, 2.0, 3.0])):
        clean, problems = D.validate({"verdict": "fix", "tool": "remesh_rows", "reason": "x",
                                      "args": {"may_resplit_side": side, "cross_features": True}}, menu, reg, set())
        assert not problems and clean["args"] == {"may_resplit_side": want, "cross_features": True}
    for bad in ({"may_resplit_side": 7}, {"may_resplit_side": "left"}, {"cross_features": "yes"}):
        _c, problems = D.validate({"verdict": "fix", "tool": "remesh_rows", "reason": "x", "args": bad}, menu, reg,
                                  set())
        assert problems


class HoleTools(FakeTools):
    """set_hole_rings refuses: the mesh round the hole already beats any zone (a final refusal)."""

    def __init__(self):
        super().__init__(None)
        self.menu = {"set_hole_rings": {"description": "rings", "args": {
            "hole": {"type": "list[int]"}, "rings": {"type": "int", "range": "1-4"}}}}

    def apply(self, mesh, cad, name, args):
        self.calls.append((name, sorted(args.get("hole") or ())))
        return Res(False, mesh, note="the mesh standing round the hole already looks better than any zone laid "
                                     "there; nothing changed")


def test_an_already_cleaner_refusal_is_final_for_that_hole():
    holed = grid(drop={(4, 4)})
    tools = HoleTools()
    model = Model({"verdict": "fix", "tool": "set_hole_rings", "args": {"hole": "H1", "rings": 1}, "reason": "rings",
                   "sure": True})
    r = _run(tools, model, mesh=holed)
    assert len(tools.calls) == 1 and r.kept == 0
    # (AILOOP-11: the refusal keeps set_hole_rings off that hole; with no other tool the area is set aside unasked)
    assert r.log["events"][1]["outcome"] == "no tool offered" and "set_hole_rings" in r.log["events"][1]["why"]
    assert len(model.seen) == 1
    assert any(k.startswith("set_hole_rings|hole@") for k in r.log["final_refusals"])


def test_the_strip_ratio_is_the_rectangles_long_side_over_its_short_side():
    assert abs(L.strip_ratio(40.0 * 2.0, 2 * (40.0 + 2.0)) - 20.0) < 1e-9
    assert L.strip_ratio(100.0, 40.0) == 1.0          # a square: no strip
    assert L.strip_ratio(100.0, 30.0) == 1.0          # no rectangle fits (rounder than a square)


def test_tools_failing_their_cheap_test_are_left_off_the_menu():
    from types import SimpleNamespace
    m = grid()
    n = len(m.quads) + len(m.trias)
    labels = ["A"] * n
    f = SimpleNamespace(labels=labels, patch=np.zeros(n, dtype=int), shape={0: (400.0, 80.0)}, holes=[])
    reg = SimpleNamespace(elements=tuple(range(n)), faces=["A"], patch=0, holes=[], signature="s")
    blocked: dict = {}
    assert "exactly two" in L.precheck("junction_rows", reg, f, m, blocked, "s")
    assert "no face part here is a strip" in L.precheck("strip_rows", reg, f, m, blocked, "s")
    assert L.FaceMap(m, f).names(range(n)) == ["A"]
    assert L.precheck("set_hole_rings", reg, f, m, blocked, "s") == "no hole in the area"
    assert L.precheck("remesh_free", reg, f, m, blocked, "s") == ""
    # (two faces meeting inside the area: junction_rows passes; a long narrow face: strip_rows passes)
    f.labels = ["A" if e < n // 2 else "B" for e in range(n)]
    f.shape = {0: (40.0 * 2.0, 84.0)}
    assert L.precheck("junction_rows", reg, f, m, blocked, "s") == ""
    assert L.precheck("strip_rows", reg, f, m, blocked, "s") == ""
    # (an area-own refusal keeps the tool off there)
    assert L.area_refusal("junction_rows", "the tool did not act: junction rows: no count along the line could be")
    assert not L.area_refusal("remesh_rows", "the area did not measure better")
    blocked[L.block_key("junction_rows", reg, f, "s", fm=L.FaceMap(m, f))] = "no count along the line"
    assert L.block_key("junction_rows", reg, f, "s", fm=L.FaceMap(m, f)) == "junction_rows|faces:A|B"
    assert "no count" in L.precheck("junction_rows", reg, f, m, blocked, "s")


def test_the_menu_says_when_to_use_junction_rows_and_relay_rows():
    from types import SimpleNamespace

    from meshpipeline.engines import shell_ai_decide as D
    tools = {"junction_rows": {"description": "both faces", "run": None, "own_face": True, "args": {
        "region": {"type": "Region"}, "may_resplit_side": {"type": "bool", "default": True},
        "relay_rows": {"type": "int", "default": 1, "range": "1-3"}}},
        "remesh_rows": {"description": "rows", "run": None, "args": {
            "region": {"type": "Region"},
            "may_resplit_side": {"type": "int | [x, y, z] | \"any\" | \"long\" | None", "default": None}}}}
    menu = L.menu_of(tools)
    text = D.menu_text(menu)
    assert "WHEN: a junction" in text and "keep true" in menu["junction_rows"]["args"]["may_resplit_side"]["use_when"]
    assert "use_when" in menu["junction_rows"]["args"]["relay_rows"]
    assert "type" not in D.decide_schema(menu)["function"]["parameters"]["properties"]["args"]["properties"][
        "may_resplit_side"]
    reg = SimpleNamespace(half_u_mm=10.0, half_v_mm=5.0, centre=[0.0, 0.0, 0.0], four_sided=False)
    for v, want in ((True, True), ("false", False)):
        clean, problems = D.validate({"verdict": "fix", "tool": "junction_rows", "reason": "x",
                                      "args": {"may_resplit_side": v, "relay_rows": 2}}, menu, reg, set())
        assert not problems and clean["args"] == {"may_resplit_side": want, "relay_rows": 2}
    _c, problems = D.validate({"verdict": "fix", "tool": "junction_rows", "reason": "x",
                               "args": {"relay_rows": 5}}, menu, reg, set())
    assert problems


class Rings(FakeTools):
    """set_hole_rings hands back a pre-made patch round the hole: its triangles gone, one left in the band."""

    def __init__(self, patch):
        super().__init__(patch)
        self.menu = {"set_hole_rings": {"description": "rings", "args": {
            "hole": {"type": "list[int]"}, "rings": {"type": "int", "range": "1-4"}}}}

    def apply(self, mesh, cad, name, args):
        self.calls.append((name, sorted(args.get("hole") or ())))
        return Res(True, self.patch, touched=_near(self.patch, 0.0, 16.0, 0.0, 16.0))


class HoleThenOk(Model):
    """Fixes the hole on its first visit, then calls every area ok."""

    holes_seen = 0

    async def __call__(self, *, messages, tools, job_id="", user_id=""):
        self.seen.append(messages)
        if tools[0]["function"]["name"] == "decide":
            if "round hole H1" in messages[1]["content"][0]["text"]:
                self.holes_seen += 1
                if self.holes_seen == 1:
                    return _reply("decide", {"verdict": "fix", "tool": "set_hole_rings",
                                             "args": {"hole": "H1", "rings": 1}, "reason": "rings", "sure": True})
            return _reply("decide", {"verdict": "ok", "reason": "fine", "sure": True})
        return await super().__call__(messages=messages, tools=tools)


def test_holes_go_first_and_the_band_round_a_fixed_hole_is_next():
    far = {(13, 12), (13, 13), (14, 12), (14, 13), (12, 13), (12, 12)}
    before = grid(16, 16, split={(2, 3), (3, 2), (1, 2), (2, 1)} | far, drop={(2, 2)})
    after = grid(16, 16, split={(7, 3)} | far, drop={(2, 2)})
    r = _run(Rings(after), HoleThenOk(None), mesh=before)
    evs = r.log["events"]
    # the hole goes first although the far tangle scores worse
    assert evs[0]["facts"][0].startswith("The area round hole H1") and evs[0]["outcome"] == "kept"
    assert evs[0]["band"]["areas_in_band"]
    # then the band round it (the hole itself, then the triangle the edit left beside it), before the far tangle
    rest = [e for e in evs[1:] if not e["facts"][0].startswith("The area round hole")]
    assert len(rest) == 2
    assert any("in the band round hole H1" in x for x in rest[0]["facts"])
    assert not any("band round" in x for x in rest[1]["facts"])


def test_the_stall_guard_waits_out_a_tools_own_time_budget():
    tb = L.RegionToolBox()
    assert tb.own_seconds("junction_rows", {}) >= 60.0
    assert tb.own_seconds("remesh_rows", {"cross_features": True}) == tb.own_seconds("junction_rows", {})
    assert tb.own_seconds("remesh_free", {}) == 0.0


def test_a_junction_search_is_cut_short_in_the_child_only():
    from meshpipeline.engines.gmsh import shell_region_tools as RT
    tb = L.RegionToolBox()
    before = RT.JUNCTION_SECONDS_MAX

    class Probe:
        def __init__(self):
            self._rt = RT
            self.menu = {}

        cap_own = L.RegionToolBox.cap_own

        def apply(self, mesh, cad, name, args):
            return (RT.JUNCTION_SECONDS, RT.JUNCTION_SECONDS_MAX)

    got = L.guarded_apply(Probe(), None, None, "junction_rows", {}, limit_s=30.0, own_cap_s=20.0)
    assert got == (20.0, 20.0)
    assert RT.JUNCTION_SECONDS_MAX == before and tb.own_seconds("junction_rows", {}) == before


def test_a_panel_not_in_rows_goes_first_and_asks_for_the_panel_tool():
    # (AILOOP-12: no tool relays a whole panel yet - the model's "fix" with a spot tool is not run; the panel is
    # recorded as needing the panel tool, and nothing is applied to it)
    tools = FakeTools(CLEAN)
    del tools.menu["remesh_rows"]
    r = _run(tools, Model(FIX, "better"), panel_areas=True)
    ev = r.log["events"][0]
    assert ev["facts"][0].startswith("A WHOLE PANEL")
    assert ev["outcome"] == "needs a tool we lack" and "grid" in ev["why"]
    assert r.log["wanted_tools"] and r.kept == 0


def test_a_panel_with_no_hole_is_laid_as_rows_not_paved():
    # (AILOOP-13: on a whole panel with no hole remesh_rows is on the menu; the model's paving tool is not, so the
    # fix goes to rows and nothing is paved)
    tools = FakeTools(CLEAN)
    r = _run(tools, Model(FIX, "better"), panel_areas=True)
    ev = r.log["events"][0]
    assert ev["facts"][0].startswith("A WHOLE PANEL")
    assert all(name != "remesh_free" for name, _ in tools.calls[:1])
    assert ev["decision"]["tool"] == "remesh_rows"


class RefusesThenRows(FakeTools):
    """remesh_free refuses (it changes nothing and says why); remesh_rows hands back the clean grid"""

    def apply(self, mesh, cad, name, args):
        self.calls.append((name, sorted(args.get("region") or ())))
        if name == "remesh_free":
            return Res(False, mesh, note="the area is not one this tool can refill")
        return Res(True, self.patch, touched=_near(self.patch))


class Scripted(Model):
    """the decisions in order, the last one for ever after"""

    def __init__(self, decisions: list[dict], judge: str = "better"):
        super().__init__(decisions[0], judge)
        self.decisions, self.asked = decisions, 0

    async def __call__(self, *, messages, tools, job_id="", user_id=""):
        if tools[0]["function"]["name"] == "decide":
            self.decide = self.decisions[min(self.asked, len(self.decisions) - 1)]
            self.asked += 1
        return await super().__call__(messages=messages, tools=tools, job_id=job_id, user_id=user_id)


def test_a_tool_that_refuses_does_not_use_up_the_areas_attempts():
    # AILOOP-16: three tools in a row refused the area (nothing changed). Before, that was the area's three attempts
    # and it was set aside with the tool that works never tried; now the fourth choice still runs.
    free = [{"verdict": "fix", "tool": "remesh_free", "args": {"size_mm": k}, "reason": "refill", "sure": True}
            for k in (2.0, 2.5, 3.0)]
    rows = {"verdict": "fix", "tool": "remesh_rows", "args": {}, "reason": "lay rows", "sure": True}
    tools = RefusesThenRows(CLEAN)
    r = _run(tools, Scripted([*free, rows]))
    assert [c[0] for c in tools.calls] == ["remesh_free"] * 3 + ["remesh_rows"]
    assert r.kept == 1 and len(r.mesh.trias) == 0
    assert [e["outcome"] for e in r.log["events"]] == ["undone"] * 3 + ["kept"]


def test_refusals_are_free_only_so_many_times():
    # (a tool that keeps refusing under new arguments does not hold the loop for ever: the area is set aside)
    free = [{"verdict": "fix", "tool": "remesh_free", "args": {"size_mm": 2.0 + 0.25 * k}, "reason": "refill",
             "sure": True} for k in range(12)]
    tools = RefusesThenRows(CLEAN)
    r = _run(tools, Scripted(free))
    assert r.kept == 0 and len(tools.calls) == L.LoopSettings().max_attempts + L.FREE_REFUSALS
    assert r.stop.startswith("every flagged area was tried")


def test_a_panel_given_up_is_not_made_one_area_again():
    # AILOOP-16: when no tool could better a whole panel, the loop stopped with the areas folded into it never
    # tried. A panel given up is no longer one area: the areas on it come back one by one.
    whole = F.find(BAD, panel_areas=True)
    panel = next(r for r in whole.regions if r.kind == "panel_rows")
    c = F.element_geometry(BAD, F.conn_of(BAD))[0][list(panel.elements)].mean(axis=0)
    again = F.find(BAD, panel_areas=True, panels_given_up=[((panel.faces or [""])[0], tuple(float(x) for x in c), 1.0)])
    assert not any(r.kind == "panel_rows" for r in again.regions) and again.regions
    plain = F.find(BAD, panel_areas=False)
    assert [r.kind for r in again.regions] == [r.kind for r in plain.regions]
    # (a panel somewhere else on the same face is still taken whole)
    far = F.find(BAD, panel_areas=True, panels_given_up=[((panel.faces or [""])[0], (1e6, 0.0, 0.0), 1.0)])
    assert any(r.kind == "panel_rows" for r in far.regions)


class RefusesWholePanels(FakeTools):
    """every tool refuses an area of more than 60 elements (the whole panel); smaller areas get the clean grid"""

    def apply(self, mesh, cad, name, args):
        region = sorted(args.get("region") or ())
        self.calls.append((name, region))
        if len(region) > 60:
            return Res(False, mesh, note="the panel is not one this tool can lay")
        return Res(True, self.patch, touched=_near(self.patch))


def test_the_areas_on_a_panel_no_tool_could_better_are_tried_one_by_one():
    # (two knots far apart on a 16 x 16 panel: the panel is one area of 260 elements, each knot an area of 14)
    bad = grid(16, 16, split={(3, 3), (3, 4), (12, 12), (12, 13)})
    tools = RefusesWholePanels(grid(16, 16))
    rows = {"verdict": "fix", "tool": "remesh_rows", "args": {}, "reason": "lay rows", "sure": True}
    r = _run(tools, Scripted([rows]), mesh=bad, panel_areas=True)
    facts = [e["facts"][0] for e in r.log["events"]]
    assert facts[0].startswith("A WHOLE PANEL") and not facts[-1].startswith("A WHOLE PANEL")
    assert r.kept == 1 and len(r.mesh.trias) == 0
