# Responsibility: Verify the run box in the workspace's chat runs its steps STRICTLY IN ORDER (Areen, 18 Dec, from dev):
#   after every event of a run with a CAD repair and of one without, for FEA and for flow, at most one step is running,
#   every step above it has ended and every step below it has not started - no clock, no bar, no words. The engine is
#   said, with its reason, once it is chosen and its turn has come; each step's time is its own. A picture of a run in
#   the middle of its repair and of its design when FEATURE_SHOTS names a folder.
# Boundaries: the events go through the one dispatch (core/events.js) on the shipped page with ?mock=1; no network.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean
from test_ws_chat_flow import FEATURE_SHOTS, _open, _shots

pytestmark = pytest.mark.ui

#: the run box as it is now: each row in view with its dot, the words in it, its folded steps and its live caption
BOX = """
  const { Stage } = await import('/static/js/render/stage.js');
  const { dispatch } = await import('/static/js/core/events.js');
  document.getElementById('cc').replaceChildren();
  if (!globalThis.__box) {
    Stage.mount(); Stage.ensureProc();
    const T0 = Date.now() - 40000, iso = (t) => new Date(T0 + t * 1000).toISOString();
    Stage.clock(iso(0));
    globalThis.__box = { el: Stage.proc, iso, cur: null };
  }
  const B = globalThis.__box; document.getElementById('cc').appendChild(B.el);
  for (const { t, ...e } of __EVENTS__) B.cur = dispatch({ ...e, ts: B.iso(t) }, Stage, B.cur);
  Stage.drawLive(); Stage._drawRepairLive();
  const vis = (e) => !!e && e.checkVisibility();
  return [...B.el.querySelectorAll('.tl-node')].filter(vis).map((n) => ({
    name: n.querySelector('.nm').textContent,
    dot: [...n.querySelector('.tl-dot').classList].filter((c) => c !== 'tl-dot').join(' '),
    said: [...n.querySelectorAll('.rr-said li:not(.rr-count), .rr-said .rr-line')].map((e) => e.textContent.trim()),
    folded: n.querySelector('.tl-inner').textContent, time: n.querySelector('.dur').textContent.trim(),
    live: [...n.querySelectorAll('.rr-now')].filter(vis).map((e) => e.textContent.trim()) }));
"""


def _play(page, events):
    rows = page.evaluate("(async () => {" + BOX.replace("__EVENTS__", json.dumps(events)) + "})()", timeout=60)
    return {r["name"]: r for r in rows}


def _running(rows):
    return [n for n, r in rows.items() if r["dot"] == "active"], {n: r["live"] for n, r in rows.items() if r["live"]}


def _twice(t, kind, text, **typed):
    """One repair step as a run before 18 Dec said it: a plain step row and the typed event."""
    n = {"n": typed["problem_index"], "of": typed["problem_total"]} if "problem_index" in typed else {}
    return [{"t": t, "type": "narrate", "stage": "repair", "kind": kind, "text": text, **n},
            {"t": t, "type": "repair_progress", "stage": "repair", "text": text, **typed}]


START = [{"t": 0, "type": "stage", "stage": "engine_select"},
         {"t": 2, "type": "stage", "stage": "repair"},
         {"t": 7, "type": "repair_progress", "stage": "repair", "step": "checking", "text": "Checking your CAD"}]
ROWS = ["repair", "engine", "design", "build", "review"]
NAMES = {"Checking your CAD": "repair", "Repairing your CAD": "repair", "Choosing the engine": "engine",
         "Designing the mesh": "design", "Creating the mesh": "build", "Reviewing the mesh": "review"}
ENGINE = {"type": "note", "stage": "engine_select", "tone": "info",
          "text": "Mesh engine: Tetrahedral mesh - the part has curved faces a block mesh cannot follow"}
SETTLED = {"type": "note", "stage": "engine_select", "tone": "info",
           "text": "Mesh engine: Hex core (wall layers + cube core) - its cells follow your CAD closely"}


def _chosen_by_opus(t, engine_t):
    """An FEA solid from the builder's start: the choice opens, the attempt starts, Opus measures and names the engine."""
    return [{"t": t, "type": "stage", "stage": "engine_select"},
            {"t": t, "type": "attempt", "stage": "builder", "n": 1, "of": 3},
            {"t": t, "type": "note", "stage": "builder", "tone": "info", "text": "Designing the mesh"},
            {"t": t + 1, "type": "narrate", "stage": "builder", "kind": "plan", "text": "Measuring the holes"},
            {"t": engine_t, **ENGINE},
            {"t": engine_t + 1, "type": "narrate", "stage": "builder", "kind": "plan", "text": "Setting the sizes"}]


def _to_the_end(t):
    return [{"t": t, "type": "meshing", "stage": "builder", "engine": "gmsh", "budget_s": 600},
            {"t": t + 4, "type": "meshed", "stage": "builder", "cells": 52000, "unit": "elements"},
            {"t": t + 5, "type": "stage", "stage": "executor"},
            {"t": t + 5, "type": "note", "stage": "executor", "tone": "info", "text": "Checking the mesh"},
            {"t": t + 6, "type": "check", "stage": "executor", "statement": "Valid mesh", "ok": True},
            {"t": t + 7, "type": "stage", "stage": "reviewer"},
            {"t": t + 9, "type": "verdict", "stage": "reviewer", "verdict": "PASS", "summary": ""}]


REPAIR = [*_twice(8, "check", "Found 2 problems to fix", step="checking", problem_total=2),
          *_twice(9, "refine", "Repairing a thin gap - problem 1 of 2", step="repairing",
                  problem_type="close_faces", problem_index=1, problem_total=2),
          {"t": 14, "type": "note", "stage": "repair", "tone": "info", "text": "Repaired 2 defects: closed 2 gaps"},
          {"t": 14, "type": "receipt", "stage": "repair", "title": "What the repair did",
           "rows": [{"label": "Kept", "value": "2 fixes"}]},
          {"t": 14, "type": "repair_progress", "stage": "repair", "step": "done", "problem_total": 2,
           "problems_fixed": 2}]
NO_REPAIR = [{"t": 0, "type": "stage", "stage": "repair"},
             {"t": 0, "type": "note", "stage": "repair", "tone": "info", "text": "The repair check found nothing to fix"}]

RUNS = {
    # Areen's run (dev, 18 Dec), as it was recorded then: the engine's stage opened before the repair
    "fea_repair_as_recorded": [*START, *REPAIR, *_chosen_by_opus(15, 20)[1:], *_to_the_end(24)],
    # the same run as the server says it now: the engine's stage opens when the choice begins
    "fea_repair": [*START[1:], *REPAIR, *_chosen_by_opus(15, 20), *_to_the_end(24)],
    "fea_no_repair": [*NO_REPAIR, *_chosen_by_opus(2, 8), *_to_the_end(24)],
    # "mesh my file as uploaded", with no word from the check at all
    "fea_no_check": [*_chosen_by_opus(2, 8), *_to_the_end(24)],
    # a flow run: its engine is settled before the run starts
    "cfd_repair": [START[0], {"t": 1, **SETTLED}, *START[1:], *REPAIR,
                   {"t": 15, "type": "attempt", "stage": "builder", "n": 1, "of": 3},
                   {"t": 15, "type": "note", "stage": "builder", "tone": "info", "text": "Designing the mesh"},
                   *_to_the_end(24)],
    "cfd_no_repair": [START[0], {"t": 1, **SETTLED}, *NO_REPAIR,
                      {"t": 2, "type": "attempt", "stage": "builder", "n": 1, "of": 3},
                      {"t": 2, "type": "note", "stage": "builder", "tone": "info", "text": "Designing the mesh"},
                      *_to_the_end(24)],
}


def _in_order(rows, where):
    """ONE STEP RUNS: the ones above it have ended, the ones below it have not started and say nothing."""
    dots = [r["dot"] for r in rows.values()]
    assert [NAMES[n] for n in rows] == ROWS, (where, list(rows))
    started = [d != "" for d in dots]
    assert started == sorted(started, reverse=True), (where, dots)                 # none starts before the one above it
    assert dots.count("active") <= 1, (where, dots)
    for i, d in enumerate(dots):
        if d == "active":
            assert "" not in dots[:i] and not any(dots[i + 1:]), (where, dots)     # all above ended, none below begun
    for name, r in rows.items():
        if r["dot"] == "":
            assert r["said"] == [] and r["live"] == [] and r["time"] == "" and r["folded"] == "", (where, name, r)
        if r["dot"] != "active":
            assert r["live"] == [], (where, name, r)


@pytest.mark.parametrize("run", list(RUNS))
def test_the_steps_run_strictly_in_order_after_every_event(page, base_url, run):
    _open(page, base_url)
    ran = []
    for n, e in enumerate(RUNS[run]):
        rows = _play(page, [e])
        _in_order(rows, (run, n, e))
        for name in _running(rows)[0]:
            if NAMES[name] not in ran:
                ran.append(NAMES[name])
    assert ran == [k for k in ROWS if k in ran] and {"design", "build", "review"} <= set(ran), (run, ran)
    spent = {NAMES[n]: r["time"] for n, r in rows.items()}
    # a step's time is its own working time: the engine chosen before the run took none, Opus's choice its own 5-6 s
    if run.startswith("cfd"):
        assert spent["engine"] in ("", "1 s"), spent
    else:
        assert spent["engine"] in ("5 s", "6 s"), spent
    if "repair" in run and "no_repair" not in run:
        assert rows["Repairing your CAD"]["time"] in ("11 s", "12 s", "13 s", "14 s", "15 s"), spent


def test_while_the_cad_is_repaired_the_rows_below_have_not_started(page, base_url):
    _open(page, base_url)
    rows = _play(page, [*START, *_twice(14, "check", "Checking your CAD", step="checking")])
    active, live = _running(rows)
    assert active == ["Checking your CAD"] and list(live) == active, rows
    assert live["Checking your CAD"][0].startswith("Still checking your CAD ·")
    # each problem the repair takes up, said on its own row alone, which is called a repair now
    rows = _play(page, [*_twice(20, "check", "Found 2 problems to fix", step="checking", problem_total=2),
                        *_twice(22, "refine", "Repairing a thin gap - problem 1 of 2", step="repairing",
                                problem_type="close_faces", problem_index=1, problem_total=2)])
    active, live = _running(rows)
    assert active == ["Repairing your CAD"] and "1 of 2 problems" in live["Repairing your CAD"][0], rows
    _in_order(rows, "repairing")
    assert_clean(page, "the run box while the repair runs")
    if FEATURE_SHOTS:
        _shots(page, "runbox_repairing")


def test_the_engine_is_said_with_its_reason_once_it_is_chosen_and_then_the_design_runs(page, base_url):
    _open(page, base_url)
    rows = _play(page, [*START[1:], *REPAIR, *_chosen_by_opus(15, 20)[:4]])
    assert _running(rows)[0] == ["Choosing the engine"], rows
    assert rows["Choosing the engine"]["said"] == [], rows
    assert "closed 2 gaps" in rows["Repairing your CAD"]["folded"] and "2 fixes" in rows["Repairing your CAD"]["folded"]
    rows = _play(page, _chosen_by_opus(15, 20)[4:])
    engine = rows["Choosing the engine"]
    assert engine["said"] == ["Tetrahedral mesh", "Why: the part has curved faces a block mesh cannot follow."], engine
    assert engine["dot"] == "done"
    active, live = _running(rows)
    assert active == ["Designing the mesh"] and live["Designing the mesh"][0].startswith("Still setting the sizes"), rows
    assert_clean(page, "the run box once the engine is named")
    if FEATURE_SHOTS:
        _shots(page, "runbox_designing")


def test_an_engine_settled_before_the_run_waits_for_its_turn(page, base_url):
    _open(page, base_url)
    rows = _play(page, [START[0], {"t": 1, **SETTLED}, *START[1:]])
    assert _running(rows)[0] == ["Checking your CAD"], rows
    assert rows["Choosing the engine"]["dot"] == "" and rows["Choosing the engine"]["said"] == [], rows
    rows = _play(page, REPAIR)
    engine = rows["Choosing the engine"]
    assert engine["dot"] == "done" and engine["said"] == ["Hex core (wall layers + cube core)",
                                                          "Why: its cells follow your CAD closely."], engine
