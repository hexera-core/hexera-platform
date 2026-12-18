# Responsibility: Verify the Pipeline fills in LIVE from the run box's own steps (Areen, 18 Dec: 47 minutes into a CAD
#   repair it said "no steps recorded yet"): after every event of a run with a repair and of one without, its cards are
#   the run box's rows - same steps, order, states, times and words; the CAD repair has a box only when it was chosen,
#   with each problem and what was done; a repair that stops for an approval says so; a finished build keeps the box,
#   with the part before and after when they were kept, and a number the record does not have is not there. The step at
#   work stays in view until the user scrolls for themselves, and again once the window is opened anew.
# Boundaries: the run's events go through the one dispatch (core/events.js) into the real run box (render/stage.js) on
#   the shipped page; the workspace api and the 3D view are stood in for by recorders. No network.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean
from test_ws_plot_chart import PRELUDE
from test_ws_plot_frame import _ready

pytestmark = pytest.mark.ui

JOB = "ea78800f-0000-4000-8000-000000000001"
BUILD = {"number": 1, "id": "b_1", "job_id": JOB, "status": "building", "status_words": "Building", "engine": "",
         "steps": [], "facts": {}, "checks": [], "tries": [], "pictures": [], "fails": 0, "summary": ""}

SETUP = """
  (async () => {
    const host = __PRELUDE__;
    host.style.width = '1500px';
    const css = document.createElement('link'); css.rel = 'stylesheet'; css.href = '/static/css/ws_pipeline.css';
    await new Promise((ok) => { css.onload = css.onerror = ok; document.head.appendChild(css); });
    const { Stage } = await import('/static/js/render/stage.js');
    const { dispatch } = await import('/static/js/core/events.js');
    const { readRun } = await import('/static/js/workspace/pipeline/live_run.js');
    const { createPipelineView } = await import('/static/js/workspace/pipeline/pipeline_view.js');
    Stage.mount(); Stage.ensureProc();
    const T0 = Date.now() - 400000, iso = (t) => new Date(T0 + t * 1000).toISOString();
    Stage.clock(iso(0));
    const D = window.__D = __D__;
    let cur = null, ctx = {};
    window.__calls = [];
    const api = {
      fields: async () => ({ fields: [] }), listBuilds: async () => ({ builds: [D.build] }),
      getBuild: async () => D.build, buildOutputs: async () => ({ outputs: D.outputs || [] }),
      listStudies: async () => ({ studies: [] }), job: async () => ({ repair: D.repair, file: 'seat_belt.step' }),
      review: async () => D.review || null,
      surfaces: async () => { window.__calls.push('surfaces'); return D.surfaces || null; },
    };
    const view = window.__view = createPipelineView({ api, setContext: (c) => { ctx = c; }, getContext: () => ctx,
      currentPart: () => ({ sid: 's-1', build: null }), run: () => ({ job: D.page, run: readRun(Stage) }),
      compare: async (h) => { window.__calls.push('compare'); h.textContent = 'two parts';
                              return { stop() { window.__calls.push('stop'); } }; } });
    window.__Stage = Stage;
    window.__feed = (evs) => { for (const { t, ...e } of evs) cur = dispatch({ ...e, ts: iso(t) }, Stage, cur);
      Stage.drawLive(); if (Stage._rr) Stage._drawRepairLive(); view.follow(); };
    view.mount(host, { sid: 's-1' });
    return true;
  })()
"""

# the run box as it is now, read here on its own: each row in view, in order
BOX = """(() => {
  const vis = (e) => !!e && !e.closest('[hidden]');
  return [...window.__Stage.proc.querySelectorAll('.tl-node')].filter(vis).map((n) => ({ row: n.dataset.row,
    name: n.querySelector('.nm').textContent, active: n.querySelector('.tl-dot').classList.contains('active'),
    begun: n.querySelector('.tl-dot').className.trim() !== 'tl-dot', time: n.querySelector('.dur').textContent.trim(),
    now: [...n.querySelectorAll('.rr-now')].filter(vis).map((e) => e.textContent.trim())[0] || '',
    steps: [...n.querySelectorAll('.rr-steps > li .rs-t')].map((e) => e.textContent.trim()) })); })()"""

CARDS = """[...document.querySelectorAll('#t-host .wpl-flow > .wpl-box')].map((c) => ({ id: c.dataset.box,
    name: c.querySelector('.wpl-name').textContent, state: c.dataset.state || '',
    time: c.querySelector('.wpl-time').hidden ? '' : c.querySelector('.wpl-time').textContent,
    now: (c.querySelector('.wpl-now') && !c.querySelector('.wpl-now').hidden) ? c.querySelector('.wpl-now p').textContent : '',
    steps: [...c.querySelectorAll('[data-sec=steps] .wpl-k')].map((e) => e.textContent),
    said: (c.querySelector('.wpl-state') || {}).textContent || '', note: (c.querySelector('.wpl-none') || {}).textContent || '',
    counts: [...c.querySelectorAll('[data-sec=counts] li')].map((e) => e.textContent),
    problems: [...c.querySelectorAll('[data-sec=problems] li')].map((e) => [...e.children].map((x) => x.textContent)) }))"""


def _rp(t, step, text, **more):
    return {"t": t, "type": "repair_progress", "stage": "repair", "step": step, "text": text, **more}


REPAIR = [
    {"t": 2, "type": "stage", "stage": "repair"},
    _rp(3, "checking", "Checking your CAD"),
    _rp(60, "checking", "Found 3 problems to fix", problem_total=3),
    _rp(61, "repairing", "", problem_type="close_faces", problem_index=1, problem_total=3),
    _rp(100, "repairing", "", problem_type="close_faces", problem_index=1, problem_total=3, result="fixed"),
    _rp(101, "repairing", "", problem_type="low_quality", problem_index=2, problem_total=3),
    _rp(150, "repairing", "", problem_type="low_quality", problem_index=2, problem_total=3, result="left_as_is"),
    _rp(151, "repairing", "", problem_type="close_faces", problem_index=3, problem_total=3),
]
DONE = [_rp(200, "repairing", "", problem_type="close_faces", problem_index=3, problem_total=3, result="fixed"),
        _rp(201, "verifying", "Checking the repaired part"),
        _rp(230, "done", "Repair finished: 2 of 3 fixed", problem_total=3, problems_fixed=2)]
MESH = [
    {"t": 231, "type": "stage", "stage": "engine_select"},
    {"t": 232, "type": "note", "stage": "engine_select", "tone": "info",
     "text": "Mesh engine: Tetrahedral mesh - the part has curved faces a block mesh cannot follow"},
    {"t": 233, "type": "attempt", "stage": "builder", "n": 1, "of": 3},
    {"t": 234, "type": "note", "stage": "builder", "tone": "info", "text": "Designing the mesh"},
    {"t": 250, "type": "meshing", "stage": "builder", "engine": "gmsh", "budget_s": 600},
    {"t": 252, "type": "narrate", "stage": "builder", "kind": "refine", "text": "Meshing the surface"},
    {"t": 270, "type": "narrate", "stage": "builder", "kind": "fill", "text": "Filling the volume"},
    {"t": 300, "type": "meshed", "stage": "builder", "cells": 52000, "unit": "elements"},
    {"t": 301, "type": "stage", "stage": "executor"},
    {"t": 302, "type": "check", "stage": "executor", "statement": "Valid mesh", "ok": True},
    {"t": 303, "type": "stage", "stage": "reviewer"},
]
CHOSEN = {"choice": "meshing", "ran": False, "problems": []}


def _open(live, events=(), **data):
    d = {"build": BUILD, "page": JOB, "repair": CHOSEN, **data}
    live.evaluate(SETUP.replace("__PRELUDE__", PRELUDE).replace("__D__", json.dumps(d)))
    live.wait_for("window.__view.state.status === 'ready' || window.__view.state.status === 'empty'",
                  what="the pipeline to draw")
    live.settle(0.1)
    if events:
        _feed(live, events)


def _feed(live, events):
    live.evaluate(f"window.__feed({json.dumps(events)})")


def _cards(live):
    return {c["id"]: c for c in live.evaluate(CARDS)}


def _same_as_the_run_box(live, where, repair):
    """Every row the run box shows is a card, in its order, with its state, its time and its line."""
    box, cards = live.evaluate(BOX), live.evaluate(CARDS)
    rows = [r for r in box if r["row"] != "repair"]
    assert [c["id"] for c in cards] == ["cad", *(["repair"] if repair else []), *(f"run:{r['row']}" for r in rows)], (
        where, cards)
    by = {c["id"]: c for c in cards}
    if any(r["row"] == "repair" for r in box) and live.evaluate("!!window.__Stage.rows.repair"):
        # the run box that has the CAD check as its own first row runs one step at a time, and so does the pipeline
        states = [c["state"] for c in cards]
        ahead = states[states.index("todo"):] if "todo" in states else []
        assert states.count("active") <= 1 and "active" not in ahead, (where, states)
    for r in rows:
        c = by[f"run:{r['row']}"]
        assert c["name"] == r["name"] and (c["state"] == "active") == r["active"], (where, r, c)
        assert (c["state"] == "todo") == (not r["begun"]), (where, r, c)
        assert c["time"] == r["time"] and c["steps"] == r["steps"], (where, r, c)
        if r["active"] and r["now"]:
            assert c["now"] == r["now"], (where, r, c)
    mine = [r for r in box if r["row"] == "repair"]
    if repair and mine:
        c = by["repair"]
        assert (c["state"] == "active") == mine[0]["active"] and c["time"] == mine[0]["time"], (where, mine, c)
        if mine[0]["active"]:
            assert c["now"] == mine[0]["now"], (where, mine, c)
    return by


def test_a_run_with_a_repair_fills_in_after_every_event(live):
    _open(live)
    by = {}
    for n, e in enumerate([*REPAIR, *DONE, *MESH]):
        _feed(live, [e])
        # its box is there from the start where the run box has the check as a row of its own, else once it is at work
        by = _same_as_the_run_box(live, (n, e), n >= 1 or live.evaluate("!!window.__Stage.rows.repair"))
        if n == len(REPAIR) - 1:
            # 47 minutes into a repair this is what there is to see: the box, what it found and where it is
            rp = by["repair"]
            assert rp["name"] == "CAD repair" and rp["state"] == "active" and "3 of 3 problems" in rp["now"], rp
            assert rp["counts"] == ["Problems found 3", "Fixed so far 1", "Left as is 1"], rp
            assert [p[:1] + p[-1:] for p in rp["problems"]][0][1] == "Fixed", rp
            assert [p[1] for p in rp["problems"]] == ["Fixed", "Left as is", "Working on it"], rp
            assert by["cad"]["note"] == "Your uploaded part.", by["cad"]
    assert by["repair"]["counts"] == ["Problems found 3", "Fixed 2", "Left as is 1"], by["repair"]
    assert by["run:build"]["steps"][-2:] == ["Meshing the surface", "Filling the volume"], by["run:build"]
    text = live.evaluate("document.getElementById('t-host').textContent")
    assert "no steps recorded" not in text, text
    assert_clean(live, "a run with a repair, live")


def test_a_run_without_a_repair_has_no_box_for_one(live):
    _open(live, repair={"choice": "off", "ran": False, "problems": []})
    for n, e in enumerate(MESH):
        _feed(live, [e])
        _same_as_the_run_box(live, (n, e), False)
    assert "repair" not in live.evaluate("document.querySelector('#t-host').textContent").lower()
    assert_clean(live, "a run without a repair, live")


def test_a_repair_that_stops_for_an_approval_says_so(live):
    review = {"status": "open", "open": 2, "groups": [{"items": [
        {"state": "open", "measurements": {"change_mm": 0.31}}, {"state": "open", "measurements": {"change_mm": 0.4}}]}]}
    _open(live, [*REPAIR, _rp(230, "done", "Waiting for your review", problem_total=3)], review=review)
    live.evaluate("window.__Stage.awaitingReview(true)")
    live.evaluate("window.__view.follow()")
    live.settle(0.2)
    live.evaluate("window.__view.follow()")
    c = _cards(live)["repair"]
    assert c["state"] == "waiting" and c["said"] == "Waiting for you" and c["now"] == "", c
    assert c["counts"][-2:] == ["Largest move 0.4 mm", "Your approval Waiting on 2 changes"], c
    assert "Working on it" not in json.dumps(c["problems"]), c
    assert live.evaluate("document.querySelector('#t-host .wpl-status').textContent") == "Waiting for your review"
    others = [x["state"] for k, x in _cards(live).items() if k.startswith("run:")]
    assert "active" not in others, others
    # answered: the same run goes on, and nothing waits any more
    live.evaluate("window.__Stage.awaitingReview(false, {live: true}); window.__view.follow()")
    c = _cards(live)["repair"]
    assert c["state"] != "waiting" and not any("approval" in x for x in c["counts"]), c
    assert_clean(live, "a repair waiting for an approval")


# the step at work, against the window it is in
SEEN = """(() => { const h = document.getElementById('t-host'), c = h.querySelector('.wpl-box[data-state=active]');
  const a = h.getBoundingClientRect(), b = c.getBoundingClientRect();
  return { id: c.dataset.box, at: h.scrollTop, seen: b.bottom <= a.bottom + 1 && (b.top >= a.top - 1 || b.height > a.height) };
})()"""


def _short(live):
    """A narrow, low window, as on a small screen: the steps stand in one column, taller than the window."""
    live.evaluate("(() => { const h = document.getElementById('t-host'); h.style.width = '700px'; h.style.height = '420px'; "
                  "h.style.minHeight = '0'; })()")
    live.settle(0.8)


def _wheel_up(live, el):
    """The user's own wheel, turned up to the top."""
    x, y = live.evaluate(f"(() => {{ const r = {el}.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")
    for _ in range(2):
        live._send("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": x, "y": y, "deltaX": 0, "deltaY": -3000})
    live.settle(0.6)


def _glide(live, where):
    live.wait_for(f"(() => {{ window.__view.follow(); return {SEEN}.seen; }})()", what=f"the step at work in view, {where}")
    live.settle(0.6)
    return live.evaluate(SEEN)


def test_the_step_at_work_stays_in_view_until_the_user_scrolls(live):
    _open(live, REPAIR)
    _short(live)
    _glide(live, "in the repair")
    _feed(live, [*DONE, *MESH[:7]])
    at = _glide(live, "in the mesh")
    assert at["id"] == "run:build" and at["at"] > 0, at
    # still there: nothing moves while the step at work is in view
    for _ in range(3):
        live.evaluate("window.__view.follow()")
    live.settle(0.5)
    assert live.evaluate(SEEN)["at"] == at["at"]
    # the user scrolls back up, and the run goes on: the window stays where they put it
    _wheel_up(live, "document.getElementById('t-host')")
    _feed(live, MESH[7:])
    live.settle(1.2)
    assert live.evaluate("document.getElementById('t-host').scrollTop") == 0
    # put away and opened again: it follows the run again
    live.evaluate("document.getElementById('t-host').style.display = 'none'")
    live.settle(0.3)
    live.evaluate("document.getElementById('t-host').style.display = ''")
    live.settle(0.3)
    at = _glide(live, "opened again")
    assert at["at"] > 0, at
    assert_clean(live, "the pipeline keeping the step at work in view")


def test_a_list_the_user_opened_is_not_taken_away(live):
    many = [e for i in range(1, 8) for e in (
        _rp(60 + i, "repairing", "", problem_type="close_faces", problem_index=i, problem_total=9),
        _rp(60 + i + .5, "repairing", "", problem_type="close_faces", problem_index=i, problem_total=9, result="fixed"))]
    _open(live, [*REPAIR[:2], _rp(60, "checking", "Found 9 problems to fix", problem_total=9), *many,
                 _rp(70, "repairing", "", problem_type="close_faces", problem_index=8, problem_total=9)])
    _short(live)
    _glide(live, "in the repair")
    live.evaluate("document.querySelector('#t-host [data-box=repair] .wpl-more').click()")
    at = live.evaluate("document.getElementById('t-host').scrollTop")
    live.evaluate("window.__view.follow()")
    live.settle(0.8)
    assert live.evaluate("document.getElementById('t-host').scrollTop") == at
    assert_clean(live, "a list opened in the repair's box")


RECORD = {"choice": "meshing", "ran": True, "outcome": "partly_repaired", "needs_review": False, "applied": True,
          "max_change_mm": 0.0421, "seconds": 227, "counts": {"found": 3, "fixed": 2, "not_fixed": 0, "left_as_is": 1},
          "problems": [{"id": "p1", "type": "close_faces", "status": "fixed", "change_mm": 0.0421, "reason_text": ""},
                       {"id": "p2", "type": "low_quality", "status": "left_as_is", "change_mm": None,
                        "reason_text": "Removing it would change the part's shape"},
                       {"id": "p3", "type": "close_faces", "status": "fixed", "change_mm": None, "reason_text": ""}]}
FINISHED = {**BUILD, "status": "passed", "status_words": "Passed", "engine": "gmsh",
            "steps": [{"name": "Getting the machine ready", "seconds": 3, "reused": False},
                      {"name": "Meshing the surface", "seconds": 18, "reused": False},
                      {"name": "Filling the volume", "seconds": 30, "reused": False}]}


def test_a_finished_build_keeps_its_repair_with_before_and_after(live):
    skin = {"patches": [{"positions_b64": "AA=="}]}
    _open(live, build=FINISHED, repair=RECORD, page=None, surfaces={"original": skin, "repaired": skin})
    live.wait_for("!!document.querySelector('#t-host .wpl-compare')", what="the before and after button")
    cards = live.evaluate(CARDS)
    assert [c["name"] for c in cards] == ["CAD in", "CAD repair", "Surface mesh", "Volume & layers", "Quality", "Export"]
    c = cards[1]
    assert c["counts"] == ["Problems found 3", "Fixed 2", "Left as is 1", "Largest move 0.0421 mm",
                           "Your approval Not needed"], c
    assert c["time"] == "3 min 47 s", c
    assert [p[1:] for p in c["problems"]] == [["Fixed", "Moved 0.0421 mm"], ["Left as is",
                                              "Removing it would change the part's shape"], ["Fixed"]], c
    live.evaluate("document.querySelector('#t-host .wpl-compare').click()")
    live.wait_for("document.querySelector('#t-host .wpl-both-view')?.textContent === 'two parts'", what="the two parts")
    assert live.evaluate("document.querySelector('#t-host .wpl-flow').hidden") is True
    live.evaluate("document.querySelector('#t-host .wpl-both button').click()")
    assert live.evaluate("[document.querySelector('#t-host .wpl-flow').hidden, window.__calls.pop()]") == [False, "stop"]
    assert_clean(live, "a finished build with a repair")


def test_missing_numbers_are_left_out_and_a_build_that_chose_no_repair_has_no_box(live):
    bare = {"choice": "meshing", "ran": True, "outcome": "repaired", "applied": True, "problems": [
        {"id": "p1", "type": "close_faces", "status": "fixed", "reason_text": ""}]}
    _open(live, build=FINISHED, repair=bare, page=None)
    c = _cards(live)["repair"]
    assert c["counts"] == ["Problems found 1", "Fixed 1"] and c["time"] == "", c
    assert [p[1:] for p in c["problems"]] == [["Fixed"]], c
    assert live.evaluate("!!document.querySelector('#t-host .wpl-compare')") is False
    for r in ({"choice": "off", "ran": False}, {"choice": "meshing", "ran": False}, None):
        _open(live, build=FINISHED, repair=r, page=None)
        assert "repair" not in _cards(live), r
    assert_clean(live, "a finished build without a repair")


# the shipped wiring: the mock part's build carries a real-looking job id, whose record and parts the page asks for
FRAME = """(async () => {
  const J = __JOB__, repair = __REPAIR__, real = window.fetch.bind(window);
  const tri = (dz) => { const p = [[0,0,0],[.08,0,0],[.08,.05,0],[0,.05,0],[0,0,.02+dz],[.08,0,.02],[.08,.05,.02],[0,.05,.02]];
    const q = [[0,2,1],[0,3,2],[4,5,6],[4,6,7],[0,1,5],[0,5,4],[1,2,6],[1,6,5],[2,3,7],[2,7,6],[3,0,4],[3,4,7]];
    const a = new Float32Array(q.flat().flatMap((i) => p[i]));
    return { patches: [{ positions_b64: btoa(String.fromCharCode(...new Uint8Array(a.buffer))) }] }; };
  const json = (o) => new Response(JSON.stringify(o), { status: 200, headers: { 'Content-Type': 'application/json' } });
  window.__asked = [];
  window.fetch = async (u, o) => {
    const url = String(u && u.url ? u.url : u);
    if (url.includes(J)) window.__asked.push(url.split(J)[1]);
    if (url.includes(J + '/repair/surfaces')) return json({ original: tri(0), repaired: tri(.002) });
    if (url.includes('/simulation/' + J)) return json({ job_id: J, status: 'succeeded', geometry_filename: 'seat_belt.step', repair });
    const r = await real(u, o);
    if (!/\\/builds\\/(13|14)$/.test(url.split('?')[0])) return r;
    const b = await r.json();
    return json({ ...b, job_id: J });
  };
  return true;
})()"""


def test_in_the_workspace_a_running_build_follows_the_run_and_a_finished_one_shows_both_parts(live, base_url):
    _ready(live, base_url)
    live.evaluate(FRAME.replace("__JOB__", json.dumps(JOB)).replace("__REPAIR__", json.dumps(RECORD)))
    live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      const { dispatch } = await import('/static/js/core/events.js');
      const { set } = await import('/static/js/core/state.js');
      set.jobId(__JOB__);
      Stage.ensureProc();
      const T0 = Date.now() - 400000;
      Stage.clock(new Date(T0).toISOString());
      let cur = null;
      for (const { t, ...e } of __EV__) cur = dispatch({ ...e, ts: new Date(T0 + t * 1000).toISOString() }, Stage, cur);
      window.__reg.openWindow('pipeline', { builds: [13] });
      return true; })()""".replace("__JOB__", json.dumps(JOB)).replace("__EV__", json.dumps(REPAIR)))
    pane = "document.querySelector('#workbench > .ws-pane[data-w=pipeline]')"
    live.wait_for(f"{pane} && {pane}.querySelector('.wpl-box[data-box=repair][data-state=active]')", timeout=20,
                  what="the repair at work in the workspace")
    live.wait_for(f"/3 of 3 problems/.test({pane}.querySelector('[data-box=repair] .wpl-now p').textContent)",
                  what="the line the run box says")
    live.wait_for(f"{pane}.querySelector('[data-box=cad] .wpl-engine')?.textContent === 'seat_belt.step'", what="the file")

    # in the workspace's own window: scrolled by hand it stays, and opened again it is back at the step at work
    live.evaluate(f"{pane}.style.maxHeight = '260px'")
    top = f"{pane}.querySelector('.wpl').scrollTop"
    live.wait_for(f"{top} > 0", what="the repair brought into view")
    # ... even while the window is still gliding there
    _wheel_up(live, f"{pane}.querySelector('.wpl')")
    live.settle(1.6)
    assert live.evaluate(top) == 0, live.evaluate(f"[{top}, {pane}.querySelector('.wpl').scrollHeight, "
                                                  f"{pane}.querySelector('.wpl').clientHeight]")
    live.evaluate("window.__reg.openWindow('viewer', {})")
    live.wait_for(f"{pane}.hidden", what="the pipeline put away")
    live.settle(0.3)
    live.evaluate("window.__reg.openWindow('pipeline', {builds: [13]})")
    live.wait_for(f"{top} > 0", what="the repair in view again")
    live.evaluate(f"{pane}.style.maxHeight = ''")

    live.evaluate("window.__reg.openWindow('pipeline', {builds: [14]})")
    live.wait_for(f"!!{pane}.querySelector('.wpl-compare')", timeout=20, what="the before and after button")
    live.evaluate(f"{pane}.querySelector('.wpl-compare').click()")
    live.wait_for(f"{pane}.querySelectorAll('.wpl-both-view .rpv-switch button').length === 4", timeout=30,
                  what="the repair view with its switches")
    live.evaluate(f"{pane}.querySelector('.wpl-both-bar button').click()")
    assert live.evaluate(f"{pane}.querySelector('.wpl-both').hidden") is True
    assert_clean(live, "the pipeline of a run with a repair, in the workspace")
