# Responsibility: Pin TIME-28 and LAD-cfd-32 - every cfMesh step runs under a budget from the plan's cells, a budget
# that runs out with nothing valid hands the run on at once in plain words, and a plan that cannot fit is not started.
from __future__ import annotations

import json
import time

import pytest

from meshpipeline.engines.cfmesh import budgets as B
from meshpipeline.engines.cfmesh import native as N


def test_the_budgets_scale_with_the_plans_cells_from_the_measured_rates():
    small, big = B.mesher(100_000), B.mesher(2_500_000)
    assert small.budget_s == int(3 * (180 + 100_000 / 17_000))          # the fixed part covers a small slow case
    assert big.budget_s == int(3 * (180 + 2_500_000 / 17_000))          # 16 minutes for a 2.5 M-cell plan
    assert 15 * 60 <= big.budget_s <= 17 * 60
    assert B.optimise(5_240_000, 10).budget_s == int(3 * (60 + 52_400_000 / 150_000))
    eng = B.engine(2_000_000, 10)
    assert eng.budget_s == int(3 * (B.mesher(2e6).planned_s + B.optimise(2e6, 10).planned_s + B.post(2e6).planned_s))
    assert eng.budget_s < 60 * 60                                       # the wing's 2 h 45 min would be under an hour
    assert B.mesher(None).budget_s == int(3 * 180) and B.features().budget_s == 300
    assert B.mesher(0).budget_s >= B.STEP_FLOOR_S


def test_every_measured_lab_mesh_fits_its_budget():
    # (planned cells, cartesianMesh seconds measured on the lab VM, 4 Dec 2026)
    for planned, took in [(123_663, 4.8), (376_068, 13.9), (300_965, 192.8), (66_236, 50.7), (968_325, 57.3),
                          (1_533_700, 50.6), (4_085_112, 119.1), (5_193_376, 303.3)]:
        assert took < B.mesher(planned).budget_s / 2, planned            # every one with room to spare


def test_a_trip_is_said_in_plain_words_with_no_tool_name():
    w = B.trip_words("mesher", 975, 2_470_000)
    assert w == "building the cells ran past the 16 minutes given to a mesh of about 2.5 million cells"
    assert "cartesianMesh" not in B.trip_words("optimise", 600, 79_000)
    assert B.trip_words("optimise", 600, 79_000).startswith("improving cell quality ran past the 10 minutes")


def test_a_plan_that_cannot_fit_the_machine_is_not_started():
    stop = B.memory_stop(17_542_437, allowed_gib=18.0)                 # the lab wing on an 18 GB slot
    assert stop and stop["rule"] == "LAD-cfd-32" and stop["need_gib"] > 40
    assert "more than the 18 GB this machine has" in stop["words"]
    assert B.memory_stop(2_000_000, allowed_gib=32.0) is None         # 5 GiB on a 32 GiB machine fits
    assert B.memory_stop(None, allowed_gib=8.0) is None               # no plan: nothing is guessed


def _case(ws, cells: int):
    (ws / "system").mkdir(parents=True, exist_ok=True)
    (ws / "system" / "meshDict").write_text('surfaceFile "geom.stl";\nmaxCellSize 0.1;\n')
    (ws / "system" / "run_plan.json").write_text(json.dumps({"estimated_cells": cells}))
    return ws


def test_a_fake_slow_mesher_is_stopped_at_its_budget_and_the_run_is_handed_on(tmp_path, monkeypatch):
    # THE FAKE SLOW TOOL: a cartesianMesh that would take a minute; its budget is a second
    ws = _case(tmp_path / "case", 1)
    bashrc = tmp_path / "bashrc"
    bashrc.write_text("cartesianMesh() { echo 'Creating octree'; sleep 60; }\n")
    monkeypatch.setattr(B, "MESHER_FIXED_S", 0.4)
    monkeypatch.setattr(B, "STEP_FLOOR_S", 1.0)
    monkeypatch.setattr(B, "memory_stop", lambda *_a, **_k: None)
    t = time.monotonic()
    out = N._run_cartesian_mesh_local(ws, bashrc=str(bashrc), timeout=3600)
    took = time.monotonic() - t
    assert took < 30, took                                             # never the minute, never the machine's wall
    trip = out["budget_tripped"]
    assert trip["step"] == "mesher" and trip["rule"] == "TIME-28" and not out.get("timed_out")
    assert trip["words"].startswith("building the cells ran past the")
    assert B.read_record(ws)["budget_tripped"]["step"] == "mesher"
    # ...and the builder ends the attempt there: a told step aside, never a guard-trip replay
    from meshpipeline.agents.builder.tool_context import HANDS_OFF
    from meshpipeline.agents.builder.tools.meshing import _handed_on
    from meshpipeline.engines.preflight import read_refusal
    got = _handed_on(ws, out)
    assert got[HANDS_OFF] is True and got["success"] is False
    ref = read_refusal(ws)
    assert ref.cause == "engine_crashed" and ref.facts["stepped_aside"] and ref.facts["step_budget"]
    assert ref.facts["reason"] == trip["words"] and ref.facts["rule"] == "TIME-28"


def test_a_told_step_aside_moves_the_ladder_on_with_the_budgets_words():
    from meshpipeline.pipeline.engine_fallback import classify
    words = "building the cells ran past the 16 minutes given to a mesh of about 2.5 million cells"
    f = classify({"executor_success": False, "executor_failed_gate": "finalize", "engine": "cfmesh",
                  "executor_failure_cause": "engine_crashed",
                  "executor_failure_facts": {"stepped_aside": True, "reason": words, "step_budget": True,
                                             "deterministic": True, "meshers_started": 1}})
    assert f is not None and f.stepped_aside and words in f.reason


def test_a_plan_past_the_machine_is_not_started_and_reads_as_out_of_memory(tmp_path, monkeypatch):
    ws = _case(tmp_path / "case", 17_542_437)
    monkeypatch.setattr(B, "machine_gib", lambda: 18.0)
    called = []
    monkeypatch.setattr(N, "run_guarded", lambda *a, **k: called.append(a))
    out = N._run_cartesian_mesh_local(ws, bashrc="/nowhere/bashrc", timeout=3600)
    assert called == []                                                # nothing started
    assert out["out_of_memory"] is True and out["early_stop"]["rule"] == "LAD-cfd-32"
    assert out["used_gib"] > 40


def test_the_rescue_tells_a_budget_stop_that_kept_a_valid_mesh_and_one_that_hands_on():
    from meshpipeline.engines.cfmesh.rescue import note
    bt = {"step": "optimise", "words": B.trip_words("optimise", 600, 2_200_000)}
    kept = note({"trigger": "worst cell 72 degrees", "budget_tripped": bt, "guard_kept": "as built",
                 "after": {"cells": 2_200_000, "max_non_ortho": 70.0}})
    assert "Improving cell quality ran past the 10 minutes" in kept and "is kept" in kept
    handed = note({"trigger": "worst cell 88 degrees", "budget_tripped": bt, "hand_over": True})
    assert "no valid mesh in hand" in handed and "next engine" in handed


@pytest.mark.parametrize("counts, stopped", [
    ([1371, 900, 905, 910, 902, 950], True),       # never under its best of 900 for four passes
    ([1371, 900, 850, 700, 650], False),            # still getting better
    ([45, 0, 0, 0, 0, 0], False),                   # nothing left to improve is not a stall
])
def test_the_optimiser_is_stopped_when_its_bad_faces_stop_falling(counts, stopped):
    from meshpipeline.engines.cfmesh.rescue import untangle_plateau
    log = "Exec : improveMeshQuality -nLoops 10\n" + "".join(
        f"Iteration 0. Number of bad faces is {n}\nIteration 1. Number of bad faces is {n}\n" for n in counts)
    assert bool(untangle_plateau(log)) is stopped
