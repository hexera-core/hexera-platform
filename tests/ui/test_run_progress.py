# Responsibility: Verify a mesh run's live line in a real browser, fed through the one event dispatch
# a live or replayed run goes through: waiting for a worker, the engine and why, the design, meshing
# with what the mesher says it is doing, checking, the review, and how the run ended - always inside
# the one of the four rows running now, a rebuild running the rows again, and nothing moving once it ends.
# Boundaries: the console's own modules in the page; no network.
from __future__ import annotations

import re

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

#: the five steps "Creating the mesh" shows on every route (core/run_format.BUILD_STEPS)
STEPS = ("Getting the machine ready", "Meshing the surface", "Filling the volume", "Boundary layers",
         "Improving the elements", "Improving the cells")

SETUP = """
  const { Stage } = await import('/static/js/render/stage.js');
  const { dispatch } = await import('/static/js/core/events.js');
  Stage.mount();
  let cur = null;
  const ev = (e) => { cur = dispatch(e, Stage, cur); };
  const MARKS = ['done', 'bad', 'back', 'warn', 'nomesh', 'skip', 'ended', 'active'];
  // THE ONE CAPTION (core/run_format): inside the running step on "Creating the mesh", under the facts elsewhere;
  // the rows say what each one did
  const line = () => { const l = [...document.querySelectorAll('.proc .rr-live, .proc .rs-live')]
      .find(e => !e.hidden && e.querySelector('.rr-now'));
    return { live: !!l, row: l ? l.closest('.tl-node').dataset.row : '',
      now: l ? l.querySelector('.rr-now').textContent : '', note: l?.querySelector('.rr-note')?.textContent || '',
      // the mesher's step running now, listed above the line (owner, 2026-12-01)
      step: (document.querySelector('.proc [data-row=build] .rr-steps li.now .rs-t') || {}).textContent || '',
      rows: [...document.querySelectorAll('.proc .tl-node')].map(n =>
        MARKS.filter(m => n.querySelector('.tl-dot').classList.contains(m)).join(' ') + ':'
        + n.dataset.row + ':' + n.querySelector('.rr-said').textContent),
      title: document.querySelector('.proc-title').textContent }; };
"""


def test_the_run_line_follows_the_run_row_by_row(live):
    out = live.evaluate("(async () => {" + SETUP + """
      Stage.ensureProc();
      Stage.waiting('Waiting for a worker - about 4 min while the fleet wakes up');
      const waiting = line();
      ev({type:'stage', stage:'engine_select'});
      ev({type:'note', stage:'engine_select', text:'Mesh engine: snappyHexMesh - it did best in our lab on shapes like this one', tone:'info'});
      ev({type:'stage', stage:'builder'});
      const planning = line();
      ev({type:'plan', stage:'builder', summary:'about 2.1M cells, 5 wall layers, finer cells in the wake'});
      ev({type:'meshing', stage:'builder', engine:'snappy', budget_s:1800, history:{typical_s:240, p10_s:200, p90_s:300, n:12}});
      ev({type:'mesh_stage', stage:'builder', key:'layers', label:'adding wall layers'});
      const meshing = line();
      ev({type:'meshed', stage:'builder', cells:2081224});
      ev({type:'stage', stage:'executor'});
      const checking = line();
      ev({type:'stage', stage:'reviewer'});
      const reviewing = line();
      ev({type:'verdict', stage:'reviewer', verdict:'PASS'});
      Stage.final({pass:true, createdAt:'2026-10-19T10:00:00Z', endedAt:'2026-10-19T10:07:12Z', attempts:1});
      return {waiting, planning, meshing, checking, reviewing, done: line(),
              clock: document.getElementById('proc-clock').textContent};
    })()""", timeout=60)
    w = out["waiting"]
    # the wait is said once, as the line itself (S03-10): never again as a note under it
    assert w["live"] and w["row"] == "repair" and "fleet wakes up" in w["now"] and not w["note"], w
    p = out["planning"]
    # every caption in the one format: "Still <doing> · <elapsed>" when nothing is counted
    assert p["row"] == "design" and re.match(r"^Still designing the mesh · \d", p["now"]), p
    # the engine's facts: the engine, then why
    assert p["rows"][1] == "done:engine:snappyHexMeshWhy: it did best in our lab on shapes like this one.", p["rows"]
    m = out["meshing"]
    assert m["row"] == "build" and m["step"] in STEPS and re.match(r"^Still [a-z].* · \d", m["now"]), m
    assert any(r.startswith("done:design:Plan: about 2.1M cells, 5 wall layers, finer cells in the wake")
               for r in m["rows"]), m["rows"]
    c = out["checking"]
    assert c["row"] == "review" and re.match(r"^Still running the checks · \d", c["now"]), c
    assert any(r.startswith("done:build:") and r.endswith("Mesh built: 2,081,224 cells.") for r in c["rows"]), c["rows"]
    assert re.match(r"^Still reviewing the mesh against your brief · \d", out["reviewing"]["now"]), out["reviewing"]
    d = out["done"]
    assert not d["live"] and d["title"] == "Mesh ready" and out["clock"] == "7 min 12 s"
    assert d["rows"][0] == "skip:repair:No CAD check was run.", d["rows"]        # (no check in these events)
    assert all(r.startswith("done:") for r in d["rows"][1:]), d["rows"]
    assert_clean(live, "the run box through a whole run")


def test_a_rebuild_runs_the_rows_again_and_a_failed_run_stops_where_it_was(live):
    out = live.evaluate("(async () => {" + SETUP + """
      ev({type:'attempt', n:1});
      ev({type:'stage', stage:'builder'});
      ev({type:'meshing', stage:'builder', engine:'cfmesh', budget_s:600});
      ev({type:'meshed', stage:'builder', cells:900000});
      ev({type:'stage', stage:'reviewer'});
      ev({type:'verdict', stage:'reviewer', verdict:'FAIL'});
      ev({type:'attempt', n:2});
      ev({type:'stage', stage:'builder'});
      ev({type:'meshing', stage:'builder', engine:'cfmesh', budget_s:600});
      const second = line();
      Stage.final({pass:false, createdAt:'2026-10-19T10:00:00Z', endedAt:'2026-10-19T10:30:00Z'});
      return {second, ended: line()};
    })()""", timeout=60)
    s = out["second"]
    # the new attempt: one line with the reason, its own heading, and its steps from the first
    assert s["row"] == "build" and s["step"] == "Getting the machine ready", s
    assert re.match(r"^Still getting the machine ready · \d", s["now"]), s
    build = next(r for r in s["rows"] if ":build:" in r)
    assert "The last try stopped: the review asked for changes · building it again" in build and "Attempt 2" in build
    # a pinned engine is named by its plain label, never its id
    assert s["rows"][1] in ("skip:engine:", "done:engine:Cube mesh (even layer along the wall)"), s["rows"]
    assert any(r.startswith("back:review:") for r in s["rows"]), s["rows"]
    e = out["ended"]
    assert not e["live"] and e["title"] == "Run failed"
    assert any(r.startswith("bad:build:") for r in e["rows"]), e["rows"]


def test_a_mesh_far_past_its_usual_time_says_so(live):
    out = live.evaluate("""(async () => {
      const { createRunProgress } = await import('/static/js/render/run_progress.js');
      let t = 0; const m = createRunProgress(() => t);
      m.lane('builder', 0);
      m.meshing('snappy', 1000, {typical_s: 240}, 0);
      t = 200e3; const usual = m.view().note;
      t = 300e3; const longer = m.view().note;
      t = 850e3; const near = m.view().note;
      t = 1100e3; const past = m.view().note;
      m.final({pass: false}, 1100e3);
      return {usual, longer, near, past, live: m.view().live};
    })()""", timeout=60)
    assert out["usual"] == ""
    assert out["longer"] == "Taking longer than similar runs (usually about 4 min)."
    assert out["near"] == "If it's still going at 16 min, it stops by itself."
    assert out["past"].startswith("Past its time limit") and out["live"] is False


def test_a_count_with_an_estimate_draws_a_bar_under_the_words_and_a_count_alone_draws_none(live):
    out = live.evaluate("(async () => {" + SETUP + """
      const bar = () => { const i = document.querySelector('.proc .rs-live .rr-bar > i, .rr-live:not([hidden]) .rr-bar > i');
        return i ? {width: i.style.width, moving: i.parentElement.classList.contains('moving'),
                    hidden: i.parentElement.getAttribute('aria-hidden')} : null; };
      ev({type:'stage', stage:'builder'});
      ev({type:'meshing', stage:'builder', engine:'cfmesh', budget_s:1800});
      ev({type:'narrate', stage:'builder', kind:'fill', text:'Filling the volume', n:1220000, unit:'cells'});
      const countOnly = {now: line().now, step: line().step, bar: bar()};
      ev({type:'narrate', stage:'builder', kind:'fill', text:'Filling the volume', n:1220000, of:1900000, unit:'cells'});
      const both = {now: line().now, bar: bar()};
      // a heartbeat says no numbers of its own: the bar holds where it was
      ev({type:'narrate', stage:'builder', kind:'fill', text:'Still filling the volume · 12 min'});
      const beating = {now: line().now, bar: bar()};
      ev({type:'meshed', stage:'builder', cells:1900000});
      return {countOnly, both, beating, afterMesh: bar()};
    })()""", timeout=60)
    # the step is one of the five; its caption says the count only against a total - a count alone is "Still ..."
    assert out["countOnly"]["step"] == "Filling the volume", out["countOnly"]
    assert re.match(r"^Still filling the volume · \d", out["countOnly"]["now"]), out["countOnly"]
    assert out["countOnly"]["bar"]["moving"] and not out["countOnly"]["bar"]["width"]   # never 0% of nothing
    assert re.match(r"^Filling the volume · 1\.2M of about 1\.9M cells · \d", out["both"]["now"]), out["both"]
    assert out["both"]["bar"] == {"width": "64.2%", "moving": False, "hidden": "true"}
    assert out["beating"]["bar"]["width"] == "64.2%"            # a heartbeat moves nothing
    # the mesh is counted out: the one bar no longer claims a fraction while the build hands over
    assert out["afterMesh"] is None or (out["afterMesh"]["moving"] and not out["afterMesh"]["width"]), out["afterMesh"]
    assert_clean(live, "the live line with a count and an estimate")


def test_the_bar_caps_at_full_and_never_walks_backwards(live):
    out = live.evaluate("""(async () => {
      const { createRunProgress } = await import('/static/js/render/run_progress.js');
      const { progressHtml } = await import('/static/js/render/check_progress.js');
      let t = 0; const m = createRunProgress(() => t);
      const say = (n, of) => m.narrate({kind:'fill', text:'Filling the volume', n, of, unit:'cells'}, t);
      m.lane('builder', 0);
      m.meshing('cfmesh', 1800, {}, 0);
      say(900000, 1900000);   const half = m.view().progress;
      say(820000, 1900000);   const reread = m.view();     // the mesher re-read its log: smaller
      say(2400000, 1900000);  const over = m.view();       // an `of` smaller than the count
      const width = (p) => (progressHtml(p, {}).match(/gp-bar[^]*?width:([^"]+)"/) || [])[1] || '';
      // a rebuild starts the estimate again from nothing
      m.attempt(2, t); m.lane('builder', t); m.meshing('cfmesh', 1800, {}, t);
      say(100000, 1900000);
      return {half, reread: reread.progress, over: over.progress, overWords: over.current,
              overWidth: width(over), rebuilt: m.view().progress};
    })()""", timeout=60)
    assert round(out["half"], 4) == 0.4737
    assert round(out["reread"], 4) == 0.4737                   # held, not walked back
    assert out["over"] == 1 and out["overWidth"] == "100.0%"   # capped, never past its track
    assert out["overWords"] == "Filling the volume · 2.4M of about 1.9M cells…"
    assert round(out["rebuilt"], 4) == 0.0526                  # a new mesh, a new estimate


def test_passing_the_estimate_holds_the_bar_at_full_and_the_next_mesh_starts_with_none(live):
    out = live.evaluate("(async () => {" + SETUP + """
      const bar = () => { const i = document.querySelector('.proc .rs-live .rr-bar > i, .rr-live:not([hidden]) .rr-bar > i');
        return i ? i.style.width : null; };
      const say = (n, of) => ev({type:'narrate', stage:'builder', kind:'fill',
                                 text:'Filling the volume', n, of, unit:'cells'});
      ev({type:'stage', stage:'builder'});
      ev({type:'meshing', stage:'builder', engine:'cfmesh', budget_s:1800});
      say(1800000, 1900000);
      const nearly = {now: line().now, bar: bar()};
      // PAST THE ESTIMATE: contracts/mesh_progress stops sending `of`, so the words drop their
      // claim - but the bar holds at full rather than vanishing where a user is watching hardest
      say(2900000, undefined);
      const past = {now: line().now, bar: bar()};
      // a stage that counts nothing at all moves it no further and does not take it away
      ev({type:'narrate', stage:'builder', kind:'check', text:'Finishing up'});
      const quiet = {now: line().now, step: line().step, bar: bar()};
      // the rebuild after that overshoot starts empty: it has had no estimate of its own yet
      ev({type:'meshed', stage:'builder', cells:2900000});
      ev({type:'attempt', n:2});
      ev({type:'stage', stage:'builder'});
      ev({type:'meshing', stage:'builder', engine:'cfmesh', budget_s:1800});
      const rebuilt = {now: line().now, bar: bar()};
      say(300000, undefined);
      return {nearly, past, quiet, rebuilt, countOnlyRebuild: bar()};
    })()""", timeout=60)
    assert re.match(r"^Filling the volume · 1\.8M of about 1\.9M cells · \d", out["nearly"]["now"]), out["nearly"]
    assert out["nearly"]["bar"] == "94.7%"
    # PAST THE ESTIMATE the count claims no total: the one bar keeps moving, never a fraction past its track
    assert re.match(r"^Still filling the volume · \d", out["past"]["now"]) and out["past"]["bar"] == "", out["past"]
    # a stage that counts nothing moves the build to its next step, still one bar
    assert out["quiet"]["step"] == "Improving the cells" and out["quiet"]["bar"] == "", out["quiet"]
    assert re.match(r"^Still finishing up · \d", out["quiet"]["now"]), out["quiet"]
    # the rebuild starts its steps again, its bar moving: a new mesh inherits no fraction
    assert re.match(r"^Still getting the machine ready · \d", out["rebuilt"]["now"]), out["rebuilt"]
    assert out["rebuilt"]["bar"] == ""
    assert out["countOnlyRebuild"] == ""                  # and a count alone draws no fraction


def test_a_shell_run_meshing_its_faces_says_so_never_getting_the_next_step_ready(live):
    # 8 Dec: a shell run meshes its faces before any mesher event - the line read "Still getting the next step ready"
    # for the whole 25 minutes the faces were meshed
    out = live.evaluate("(async () => {" + SETUP + """
      Stage.ensureProc();
      ev({type:'stage', stage:'engine_select'});
      ev({type:'stage', stage:'builder'});
      ev({type:'plan', stage:'builder', summary:'a 4 mm shell'});
      ev({type:'narrate', stage:'builder', kind:'refine', text:'Meshing the faces', n:140, of:3889, unit:'faces'});
      return line();
    })()""", timeout=60)
    assert out["live"] and "next step ready" not in out["now"].lower(), out
    assert "faces" in out["now"].lower(), out
    assert_clean(live, "a shell run's faces on the live line")
