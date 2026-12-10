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
        if name == "decide":
            if self.decide is None:
                raise RuntimeError("down")
            return _reply("decide", self.decide)
        if self.judge is None:
            raise RuntimeError("down")
        return _reply("judge", {"verdict": self.judge, "reason": "rows are cleaner"})


FIX = {"verdict": "fix", "tool": "remesh_free", "args": {"size_mm": 2.0}, "reason": "refill the knot", "sure": True}


def _run(tools, model, mesh=BAD, **kw):
    s = L.LoopSettings(budget_s=kw.pop("budget_s", 60.0), keep_pictures=False)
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
    assert [e["outcome"] for e in r.log["events"]] == ["undone"] * L.LoopSettings().max_attempts
    assert "did not measure better" in r.log["events"][0]["why"]
    second = model.seen[1][1]["content"][0]["text"]
    assert "Already tried on this area" in second and "did not measure better" in second


def test_an_edit_that_looks_worse_is_undone():
    r = _run(FakeTools(CLEAN), Model(FIX, "worse"))
    assert r.kept == 0 and r.mesh is BAD
    assert r.log["events"][0]["outcome"] == "undone" and "looked worse" in r.log["events"][0]["why"]


def test_model_down_uses_the_code_choice_and_the_measures():
    tools = FakeTools(CLEAN)
    r = _run(tools, Model(None, None))
    assert tools.calls[0][0] == "remesh_rows"            # the flagged area of a grid is four-sided
    assert r.kept == 1 and r.log["events"][0]["decision"]["source"] == "fallback"
    assert "no second look" in r.log["events"][0]["why"]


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
    s = L.LoopSettings(budget_s=50.0, keep_pictures=False)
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
