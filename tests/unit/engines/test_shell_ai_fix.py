"""AILOOP-11: the shell AI fix in the product - the switch, the model role, the budgets, never costing the mesh, where
the run is made, and the plain progress and result lines."""
from __future__ import annotations

import asyncio
import json

import pytest
from tests.unit.engines.test_shell_ai_loop import BAD, CLEAN, FIX, FakeTools, Model

from meshpipeline.contracts import narration as N
from meshpipeline.engines import shell_ai_decide as D
from meshpipeline.engines import shell_ai_fix as SAF
from meshpipeline.engines import shell_ai_loop as L
from meshpipeline.engines import shell_ai_settings as S


def _settings(**kw) -> L.LoopSettings:
    base = {"budget_s": 60.0, "keep_pictures": False, "overview": False, "examples": False, "stall_s": 0.0,
            "stall_per_element_s": 0.0}
    base.update(kw)
    return L.LoopSettings(**base)


def _run(tools, model, mesh=BAD, tell=None, **kw):
    return asyncio.run(L.run(mesh, None, geometry="ab" * 12, settings=_settings(**kw), toolbox=tools, call=model,
                             tell=tell))


# ------------------------------------------------------------------------------------------------ the setting
def test_the_switch_is_off_unless_said_on(monkeypatch):
    monkeypatch.delenv("SHELL_AI_FIX", raising=False)
    assert S.mode() == "off" and not S.enabled()
    monkeypatch.setenv("SHELL_AI_FIX", "on")
    assert S.enabled()
    monkeypatch.setenv("SHELL_AI_FIX", "maybe")
    assert not S.enabled()                               # a setting that cannot be read is off


def test_the_budgets_default_and_read(monkeypatch):
    monkeypatch.delenv("SHELL_AI_FIX_MAX_SECONDS", raising=False)
    monkeypatch.delenv("SHELL_AI_FIX_MAX_CALLS", raising=False)
    assert S.max_seconds() == 600.0 and S.max_calls() == 60
    monkeypatch.setenv("SHELL_AI_FIX_MAX_SECONDS", "120")
    monkeypatch.setenv("SHELL_AI_FIX_MAX_CALLS", "8")
    assert S.max_seconds() == 120.0 and S.max_calls() == 8
    monkeypatch.setenv("SHELL_AI_FIX_MAX_CALLS", "-3")
    assert S.max_calls() == 60


def test_the_settings_are_in_the_inventory_off_by_default():
    from meshpipeline.settings.inventory import ROUTE_MATRIX, all_vars
    every = {v.name: v for v in all_vars()}
    assert every["SHELL_AI_FIX"].default == "off"
    assert every["SHELL_AI_FIX_MAX_SECONDS"].default == "600"
    assert every["SHELL_AI_FIX_MAX_CALLS"].default == "60"
    assert every["SHELL_FIXER_EFFORT"].default == "medium"
    row = next(r for r in ROUTE_MATRIX if r[0] == "shell_fixer")
    assert row[1:4] == ("SHELL_FIXER", "openai", "gpt-5.6-terra")


def test_the_role_has_its_own_route_and_call_spec():
    from meshpipeline.adapters.model_inference.call_kwargs import spec_for
    assert S.SHELL_FIXER_ROUTE.primary.provider == "openai"
    assert S.SHELL_FIXER_ROUTE.primary.model == "gpt-5.6-terra"
    assert spec_for("shell_fixer") is not None


# ------------------------------------------------------------------------------------------------ the budgets
def test_the_call_limit_stops_before_a_round_it_cannot_finish():
    tools = FakeTools(CLEAN)
    r = _run(tools, Model(FIX, "better"), max_calls=1)       # a decide and its second look need two
    assert r.stop == L.STOP_CALLS and r.kept == 0 and r.mesh is BAD and tools.calls == []


def test_the_call_limit_counts_every_call_asked():
    # (a decision and its second look are two calls; the same try asked again is not run and not judged again, so
    # the limit is set where the second round cannot start)
    r = _run(FakeTools(CLEAN), Model(FIX, "worse"), max_calls=2)
    assert r.usage.asked == 2 and r.stop == L.STOP_CALLS and r.mesh is BAD


class SlowModel(Model):
    async def __call__(self, *, messages, tools, job_id="", user_id=""):
        await asyncio.sleep(30)
        return await super().__call__(messages=messages, tools=tools)


def test_a_model_round_past_the_time_left_stops_the_loop_with_the_mesh_as_it_stood():
    r = _run(FakeTools(CLEAN), SlowModel(FIX), budget_s=0.5)
    assert r.stop == L.STOP_TIME and r.mesh is BAD and r.kept == 0


def test_an_outage_stops_the_products_loop_with_the_mesh_unchanged():
    tools = FakeTools(CLEAN)
    r = _run(tools, Model(None, None), stop_on_outage=True)
    assert r.stop == L.STOP_OUTAGE and r.mesh is BAD and tools.calls == []


class BrokenTools(FakeTools):
    def region_from_elements(self, ids):
        raise RuntimeError("boom")


def test_an_error_anywhere_in_the_loop_returns_the_mesh_as_it_stood():
    r = _run(BrokenTools(CLEAN), Model(FIX, "better"))
    assert r.stop == L.STOP_ERROR and r.mesh is BAD and r.kept == 0


# ------------------------------------------------------------------------------------------------ the hook
def _on(monkeypatch, tmp_path, *, entered=True, ready=""):
    monkeypatch.setenv("SHELL_AI_FIX", "on")
    monkeypatch.setattr(SAF, "ENTERED", [entered])
    monkeypatch.setattr(L, "model_ready", lambda: ready)
    out = tmp_path / "shell"
    out.mkdir(parents=True, exist_ok=True)
    return out


def test_with_no_model_the_mesh_is_as_made_and_said(monkeypatch, tmp_path):
    out = _on(monkeypatch, tmp_path, ready="no key for the openai provider")
    rec: dict = {}
    assert L.after_mesh(BAD, out, None, rec) is BAD
    assert rec["ai_loop"]["ran"] is False and rec["ai_loop"]["words"] == [L.NOT_RUN_WORDS["reach"]]


def test_a_run_not_started_for_the_loop_is_left_unsaid(monkeypatch, tmp_path):
    out = _on(monkeypatch, tmp_path, entered=False)
    rec: dict = {}
    assert L.after_mesh(BAD, out, None, rec) is BAD and "words" not in rec["ai_loop"]


def _fake_run(mesh, kept=1, stop="nothing is flagged"):
    async def run(*a, **kw):
        kw["tell"]("Area 1 of 1: a fresh fill")
        log = {"events": [{"signature": "s1", "outcome": "kept"}], "stop": stop, "seconds": 1.0}
        return L.LoopResult(mesh=mesh, log=log, kept=kept, stop=stop, usage=D.Usage())
    return run


def test_a_tidied_mesh_that_fails_the_hard_checks_is_not_delivered(monkeypatch, tmp_path):
    out = _on(monkeypatch, tmp_path)
    monkeypatch.setattr(L, "run", _fake_run(CLEAN))
    monkeypatch.setattr(L, "hard_checks", lambda m: (0, 0, 40) if m is BAD else (0, 0, 38))
    rec: dict = {}
    assert L.after_mesh(BAD, out, None, rec) is BAD
    assert rec["ai_loop"]["kept"] == 0 and L.UNDONE_WORDS in " ".join(rec["ai_loop"]["words"])


def test_a_tidied_mesh_is_delivered_measured_again_and_said(monkeypatch, tmp_path):
    from meshpipeline.engines import shell_progress as PROG
    out = _on(monkeypatch, tmp_path)
    monkeypatch.setattr(L, "run", _fake_run(CLEAN))
    said: list[tuple] = []
    monkeypatch.setattr(PROG, "step", lambda *a, **k: said.append(a))
    rec: dict = {}
    applied: dict = {"quality": {"trias": 4}}
    assert L.after_mesh(BAD, out, None, rec, applied=applied) is CLEAN
    assert applied["quality"]["trias"] == 0 and applied["quality"]["ai_tidied"]
    assert said[0] == ("shell_tidy",) and ("shell_tidy", "Area 1 of 1: a fresh fill") in said
    assert rec["ai_loop"]["words"][0] == "Tidying the mesh: looked at 1 area and fixed 1; triangles 4 to 0."
    clock = json.loads((out / "ai_loop" / "shell_clock.json").read_text())
    assert clock["end"] > 0
    from meshpipeline.engines.shell_run import words
    assert "Tidying the mesh: looked at 1 area" in words({"made": True, "ai_loop": rec["ai_loop"]})


# ------------------------------------------------------------------------------------------------ the words
def test_the_progress_lines_are_plain(monkeypatch):
    lines: list[str] = []
    r = _run(FakeTools(CLEAN), Model(FIX, "better"), tell=lines.append)
    assert r.kept == 1
    # (the test mesh's one area is a bare panel: the loop offers it rows, not a fresh fill)
    assert lines == ["Looking at 1 area", "Area 1 of 1: even rows"]
    retry = SAF.progress_area(4, 12, "set_hole_rings", 2, 3, "it looked worse: no")
    assert retry == "Area 4 of 12, attempt 2 of 3: rings round a hole (the last try did not look tidier)"
    for line in [*lines, retry, N.STAGES["shell_tidy"][1]]:
        assert not N.leaks(line), line


@pytest.mark.parametrize("stop", sorted(SAF.STOP_WORDS))
def test_the_result_lines_say_what_was_not_fixed_and_why(stop):
    log = {"events": [{"signature": "a", "outcome": "kept"},
                      {"signature": "b", "outcome": "undone"}, {"signature": "b", "outcome": "undone"},
                      {"signature": "c", "outcome": "sent back to the mid-surface stage"},
                      {"signature": "d", "outcome": "needs a tool we lack"}],
           "stop": stop}
    first, second = SAF.result_lines(log, 120, 30)
    assert first == "Tidying the mesh: looked at 4 areas and fixed 1; triangles 120 to 30."
    assert second.startswith("Not fixed: 1 area needs a change to the mid-surface, 1 area needs a kind of fix we do "
                             "not have yet, 1 area could not be made tidier.")
    assert second.endswith(SAF.STOP_WORDS[stop])
    for line in (first, second):
        assert not N.leaks(line), line
        assert not any(t in line for t in SAF.TOOL_WORDS)


# ------------------------------------------------------------------------------------------------ where it runs
def test_the_run_is_placed_through_the_entry_only_when_on(monkeypatch):
    argv = ["python", "-m", "meshpipeline.engines.shell_run", "ws", "step"]
    monkeypatch.delenv("SHELL_AI_FIX", raising=False)
    assert SAF.placed(argv) is None
    monkeypatch.setenv("SHELL_AI_FIX", "on")
    assert SAF.placed(argv) == ["python", "-m", SAF.ENTRY, "meshpipeline.engines.shell_run", "ws", "step"]
    assert SAF.placed(["python", "-m", "meshpipeline.engines.body_run", "ws"]) is None


def test_the_hand_over_and_the_loops_own_time(monkeypatch, tmp_path):
    monkeypatch.setenv("SHELL_AI_FIX", "on")
    monkeypatch.setenv("SHELL_AI_FIX_MAX_SECONDS", "600")
    SAF.hand_over(tmp_path, job_id="j1", owner="u1")
    SAF.stamp_end(tmp_path, 10_000.0)
    got = SAF.read(tmp_path)
    assert got["job_id"] == "j1" and got["owner"] == "u1" and got["hard_end"] == 10_000.0
    assert SAF.budget_s(tmp_path, now=1_000.0) == 600.0
    assert SAF.budget_s(tmp_path, now=10_000.0 - SAF.WRITE_S - 100.0) == 100.0
    assert SAF.budget_s(tmp_path, now=9_990.0) == 0.0
    assert SAF.room_s() == 600.0 + SAF.WRITE_S


def test_the_runs_outer_stop_follows_the_loop_up_to_its_own_room(tmp_path):
    from meshpipeline.engines.gmsh import shell_adapter as sa
    SAF.keep_run_open(tmp_path / "shell", 500.0, now=1_000.0)
    # the shell's own cap (base 100, cap 200) moved out by the loop's room only
    assert sa.outer_end(900.0, 100.0, 200.0 + 780.0, tmp_path) == 1_500.0 + sa.END_MARGIN_S
    assert sa.outer_end(900.0, 100.0, 200.0, tmp_path) == 1_100.0
