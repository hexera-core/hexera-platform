# Responsibility: Verify the Pipeline view in a real browser: every step, setting, check and output of a build lands in
#   exactly one box in the order a mesh is made, with its time or "Reused"; the view has no inputs; clicking a setting
#   puts that build, box and setting in the chip; while a study runs, "3 of 6 done" follows the study's pushes; the
#   empty and error states say plain words.
# Boundaries: the package's own modules (ui/js/workspace/pipeline/) in the console page, with the workspace api and the
#   frame stood in for by recorders. The build is the contract's example (8.2) with one step reused.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean
from test_ws_plot_chart import PRELUDE

pytestmark = pytest.mark.ui

SID = "s-pipe-1"
FIELDS = [
    {"key": "base_size_mm", "label": "Base size", "unit": "mm", "kind": "setting"},
    {"key": "growth", "label": "Growth", "unit": "", "kind": "setting"},
    {"key": "layers", "label": "Layers", "unit": "", "kind": "setting"},
    {"key": "first_layer_mm", "label": "First layer", "unit": "mm", "kind": "setting"},
    {"key": "cells", "label": "Cells", "unit": "", "kind": "measure", "better": "low"},
    {"key": "worst_shape", "label": "Worst shape", "unit": "", "kind": "measure", "better": "high"},
]
BUILD = {
    "number": 14, "id": "b_7f3a", "job_id": "1d2c", "parent": 9, "study_id": None, "round": None, "version": None,
    "status": "passed", "status_words": "Passed", "engine": "hexcore", "started_by": "opus", "worker_mode": "fix",
    "started_at": "2026-12-17T14:02:11Z", "ended_at": "2026-12-17T14:13:40Z", "seconds": 689,
    "steps": [
        {"name": "Getting the machine ready", "seconds": 48, "reused": False},
        {"name": "Meshing the surface", "seconds": 130, "reused": True},
        {"name": "Filling the volume", "seconds": 362, "reused": False},
        {"name": "Boundary layers", "seconds": 211, "reused": False},
        {"name": "Improving the elements", "seconds": 40, "reused": False},
    ],
    "facts": {"base_size_mm": 4.0, "growth": 1.2, "layers": 8, "first_layer_mm": 0.012, "cells": 3400000,
              "worst_shape": 0.23},
    "checks": [
        {"name": "Cells", "field": "cells", "op": "<=", "limit": 20000000, "value": 3400000, "result": "passed",
         "measure": None},
        {"name": "Worst shape", "field": "worst_shape", "op": ">=", "limit": 0.1, "value": 0.23, "result": "passed",
         "measure": "scaled_jacobian"},
        {"name": "Layer cover", "field": "layer_cover_pct", "op": ">=", "limit": 98, "value": 97.2,
         "result": "failed", "measure": None},
    ],
    "fails": 1, "summary": "Passed at 3.4 M cells.", "tries": [], "pictures": [],
}
OUTPUTS = [{"kind": "mesh", "label": "Fluent .msh", "bytes": 180000000, "url": "u1"},
           {"kind": "report", "label": "Mesh report", "bytes": 200000, "url": "u2"}]

SETUP = """
  (async () => {
    const host = __PRELUDE__;
    const { createPipelineView } = await import('/static/js/workspace/pipeline/pipeline_view.js');
    window.__calls = [];
    const D = __D__;
    let ctx = {};
    const api = {
      fields: async () => ({ fields: D.fields }),
      listBuilds: async () => ({ builds: D.builds }),
      getBuild: async (sid, n) => { window.__calls.push(['getBuild', n]); return D.fail ? null : D.build; },
      buildOutputs: async () => ({ outputs: D.outputs }),
      listStudies: async () => ({ studies: [] }),
    };
    const view = createPipelineView({ api,
      setContext: (c) => { window.__calls.push(['setContext', c]); ctx = c; },
      getContext: () => ctx, currentPart: () => ({ sid: D.sid, build: null }) });
    window.__view = view;
    view.mount(host, { sid: D.sid });
    return true;
  })()
"""


def setup(live, *, build=BUILD, builds=None, fail=False):
    data = {"fields": FIELDS, "build": build, "outputs": OUTPUTS, "sid": SID, "fail": fail,
            "builds": builds if builds is not None else [{"number": 14, "status": "passed"}]}
    live.evaluate(SETUP.replace("__PRELUDE__", PRELUDE).replace("__D__", json.dumps(data)))
    live.wait_for("window.__view.state.status !== 'loading' && window.__view.state.status !== 'idle'",
                  what="the pipeline to draw")


def boxes(live):
    return live.evaluate("""[...document.querySelectorAll('#t-host .wpl-box')].map(b => ({
      id: b.dataset.box, name: b.querySelector('.wpl-name').textContent,
      engine: (b.querySelector('.wpl-engine') || {}).textContent || null,
      lines: [...b.querySelectorAll('.wpl-lines li')].map(li => li.textContent),
      more: (b.querySelector('.wpl-more') || {}).textContent || null,
      count: b.querySelector('.wpl-count').hidden ? null : b.querySelector('.wpl-count').textContent,
      time: b.querySelector('.wpl-time').textContent}))""")


def test_every_fact_lands_in_one_box_in_order(live):
    setup(live)
    got = boxes(live)
    assert [b["name"] for b in got] == ["Machine", "Surface mesh", "Volume & layers", "Quality", "Export"], got
    by = {b["id"]: b for b in got}
    assert by["ready"]["time"] == "48 s"
    # the surface was reused from the earlier build: said as "Reused", not as a time
    assert by["surface"]["time"] == "Reused" and by["surface"]["lines"] == ["base size 4 mm"], by["surface"]
    assert by["volume"]["engine"] == "hex core" and by["volume"]["time"] == "9 min 33 s", by["volume"]
    assert by["volume"]["lines"] == ["growth 1.2", "layers 8", "first layer 0.012 mm"], by["volume"]
    assert by["quality"]["lines"] == ["Cells \u2264 20 M", "Worst shape \u2265 0.1", "Layer cover \u2265 98failed"], by
    assert by["export"]["lines"] == ["Fluent .msh", "Mesh report"] and by["export"]["time"] == "", by["export"]
    head = live.evaluate("document.querySelector('#t-host .wpl-head').textContent")
    assert head == "Pipeline \u00b7 Build #14Passed", head
    # the failed check, and only it, wears the failure colour (status colour only where it means something)
    seen = live.evaluate("""(() => {
      const probe = document.createElement('span'); probe.style.color = 'var(--danger)';
      document.getElementById('t-host').appendChild(probe);
      const danger = getComputedStyle(probe).color; probe.remove();
      return {danger, words: [...document.querySelectorAll('#t-host .wpl-word')].map(w => [w.textContent,
              getComputedStyle(w).color]),
              sets: [...new Set([...document.querySelectorAll('#t-host .wpl-check .wpl-set')].map(b =>
              getComputedStyle(b).color))]}; })()""")
    assert seen["words"] == [["failed", seen["danger"]]], seen
    assert seen["danger"] not in seen["sets"], seen

    # each step lands in exactly one box, and an unknown step gets a box of its own (the placing table, unit-wise)
    placed = live.evaluate("""(async () => {
      const { placeBuild } = await import('/static/js/workspace/pipeline/boxes.js');
      const b = {...__B__, steps: [...__B__.steps, {name: 'Reading the CAD', seconds: 5, reused: true},
                                   {name: 'Checking the CAD', seconds: 9, reused: true},
                                   {name: 'Writing the Fluent file', seconds: 7, reused: false},
                                   {name: 'Something new', seconds: 3, reused: false}]};
      const out = placeBuild(b, {fields: __F__, outputs: []});
      return out.map(x => [x.name, x.steps.map(s => s.name), x.settings.map(s => s.key)]);
    })()""".replace("__B__", json.dumps(BUILD)).replace("__F__", json.dumps(FIELDS)))
    names = [n for _, steps, _ in placed for n in steps]
    assert sorted(names) == sorted([s["name"] for s in BUILD["steps"]] + [
        "Reading the CAD", "Checking the CAD", "Writing the Fluent file", "Something new"]), placed
    assert len(names) == len(set(names)), placed
    order = [p[0] for p in placed]
    assert order[:2] == ["CAD in", "Check & clean"] and "Something new" in order, order
    settings = [k for _, _, ks in placed for k in ks]
    assert sorted(settings) == ["base_size_mm", "first_layer_mm", "growth", "layers"], placed
    assert_clean(live, "the pipeline of build #14")


def test_the_view_has_no_inputs_and_a_click_sets_the_chip(live):
    setup(live)
    inputs = live.evaluate("document.querySelectorAll('#t-host input, #t-host select, #t-host textarea,"
                           " #t-host [contenteditable]').length")
    assert inputs == 0
    live.evaluate("""[...document.querySelectorAll('#t-host .wpl-set')].find(b => b.textContent === 'growth 1.2')
      .click()""")
    calls = live.evaluate("window.__calls.filter(c => c[0] === 'setContext')")
    assert calls == [["setContext", {"build": 14, "step": "Volume & layers", "input": "growth"}]], calls
    pressed = live.evaluate("[...document.querySelectorAll('#t-host [aria-pressed=true]')].map(b => b.textContent)")
    assert pressed == ["growth 1.2"], pressed
    # a box's name is about the step alone
    live.evaluate("""[...document.querySelectorAll('#t-host .wpl-name')].find(b => b.textContent === 'Surface mesh')
      .click()""")
    last = live.evaluate("window.__calls.filter(c => c[0] === 'setContext').pop()")
    assert last == ["setContext", {"build": 14, "step": "Surface mesh"}], last
    assert_clean(live, "a click on a setting")


def test_more_folds_and_opens(live):
    many = {**BUILD, "checks": BUILD["checks"] + [
        {"name": "Smallest size", "field": "size_min_mm", "op": ">=", "limit": 0.2, "value": 0.4, "result": "passed",
         "measure": None}]}
    setup(live, build=many)
    q = {b["id"]: b for b in boxes(live)}["quality"]
    assert len(q["lines"]) == 3 and q["more"] == "1 more", q
    live.evaluate("document.querySelector('#t-host .wpl-box[data-box=quality] .wpl-more').click()")
    q = {b["id"]: b for b in boxes(live)}["quality"]
    assert len(q["lines"]) == 4 and q["more"] == "Fewer", q
    assert_clean(live, "N more")


def test_three_of_six_done_follows_the_study_pushes(live):
    setup(live)
    counts = live.evaluate("""(async () => {
      const { STUDY_SIX } = await import('/static/js/workspace/pipeline/mock_events.js');
      const seen = [];
      for (const m of STUDY_SIX) {
        if (m.status === 'study') window.__view.onStudy(m.study);
        else window.__view.onWorker(m);
        seen.push(document.querySelector('#t-host .wpl-study').hidden ? ''
                  : document.querySelector('#t-host .wpl-study').textContent);
      }
      return seen;
    })()""")
    assert counts[0] == "Study \u00b7 Best shape under 20 M \u00b7 0 of 6 done", counts
    assert counts[-1] == "Study \u00b7 Best shape under 20 M \u00b7 3 of 6 done \u00b7 1 failed", counts
    by = {b["id"]: b for b in boxes(live)}
    # 15, 16, 17 done; 19 is at step 3 (past the surface); 20 at step 1; 18 failed at step 2
    assert by["ready"]["count"] == "4 of 6 done", by["ready"]
    assert by["surface"]["count"] == "4 of 6 done", by["surface"]
    assert by["volume"]["count"] == "3 of 6 done", by["volume"]
    # of the three done, 15 and 17 meet both limits; 16's worst shape 0.08 is under 0.1
    assert by["quality"]["count"] == "3 of 6 done \u00b7 checks pass on 2 of 3", by["quality"]
    assert by["export"]["count"] == "3 of 6 done", by["export"]
    # the study ends: the counts go
    live.evaluate("window.__view.onStudy({...window.__view.state.study, status: 'ended'})")
    assert live.evaluate("document.querySelector('#t-host .wpl-study').hidden") is True
    assert_clean(live, "a study's progress")


def test_empty_and_error_states(live):
    setup(live, builds=[])
    words = live.evaluate("document.querySelector('#t-host .wpl-empty').textContent")
    assert words == "No build yet. Its steps show here once Opus starts the first one.", words
    setup(live, fail=True)
    words = live.evaluate("document.querySelector('#t-host .wpl-empty').textContent")
    assert words == "Build #14 could not be read just now.Try again", words
    assert_clean(live, "the empty and error states")
