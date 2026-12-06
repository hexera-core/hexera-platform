# Responsibility: Verify a run's narration in a real browser: the decisions Hexera says as it designs stay in view on the design row, the machine and the mesher's stages read in plain words with their counts on the live line of the row running, a heartbeat adds its note without losing the count, and the mesher's own label never reaches the page once the run narrates.
# Boundaries: the console's own modules in the page, fed through the one event dispatch; no network.
from __future__ import annotations

import re

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

SETUP = """
  const { Stage } = await import('/static/js/render/stage.js');
  const { dispatch } = await import('/static/js/core/events.js');
  Stage.mount();
  let cur = null;
  const ev = (e) => { cur = dispatch(e, Stage, cur); };
  // THE ONE CAPTION (core/run_format): inside the running step on "Creating the mesh", under the facts elsewhere
  const line = () => { const l = [...document.querySelectorAll('.proc .rr-live, .proc .rs-live')]
      .find(e => !e.hidden && e.querySelector('.rr-now'));
    return { now: l ? l.querySelector('.rr-now').textContent : '', note: l?.querySelector('.rr-note')?.textContent || '',
    row: l ? l.closest('.tl-node').dataset.row : '', live: !!l,
    // the mesher's steps, listed under "Creating the mesh" (owner, 2026-12-01)
    steps: [...document.querySelectorAll('[data-row=build] .rr-steps li')].map(li => li.className + ':' + li.querySelector('.rs-t').textContent),
    said: [...document.querySelectorAll('[data-row=design] .rr-dec li')].map(p => p.textContent),
    text: document.querySelector('.proc').textContent }; };
"""


def test_the_run_says_what_it_decided_and_what_it_is_doing(live):
    out = live.evaluate("(async () => {" + SETUP + """
      Stage.ensureProc();
      ev({type:'stage', stage:'builder'});
      ev({type:'narrate', stage:'builder', kind:'say', text:'The 26 fillets and 3 holes carry the stress, so they get the finest cells.'});
      ev({type:'narrate', stage:'builder', kind:'say', text:'The 26 fillets and 3 holes carry the stress, so they get the finest cells.'});
      const planning = line();
      ev({type:'narrate', stage:'builder', kind:'machine', text:'Meshing on a large machine (256 GB)'});
      ev({type:'meshing', stage:'builder', engine:'gmsh', budget_s:7200});
      const machine = line();
      ev({type:'mesh_stage', stage:'builder', key:'volume', label:'filling the solid with elements (snappyHexMesh)'});
      ev({type:'narrate', stage:'builder', kind:'fill', text:'Filling the volume', n:1230000, of:1900000, unit:'cells'});
      const filling = line();
      ev({type:'narrate', stage:'builder', kind:'fill', text:'Still filling the volume · 34 min'});
      const beat = line();
      ev({type:'meshed', stage:'builder', cells:1874815});
      Stage.final({pass:true, createdAt:'2026-10-28T10:00:00Z', endedAt:'2026-10-28T10:40:00Z', attempts:1});
      return {planning, machine, filling, beat, done: line()};
    })()""", timeout=60)
    # nothing is said while the design is made; its caption is the one format
    p = out["planning"]
    assert p["row"] == "design" and p["said"] == [] and re.match(r"^Still designing the mesh · \d", p["now"]), p
    # once done, the design's line is said once (it came twice), with the machine the mesh runs on
    said = ["The 26 fillets and 3 holes carry the stress, so they get the finest cells.",
            "Meshing on a large machine (256 GB)"]
    m = out["machine"]
    assert m["said"] == said, m["said"]
    # the build's steps are the five fixed names, the running one marked; its caption carries the count and total
    assert m["steps"] == ["now:Getting the machine ready"], m["steps"]
    f = out["filling"]
    assert f["steps"] == ["done:Getting the machine ready", "now:Filling the volume"], f["steps"]
    assert re.match(r"^Filling the volume · 1\.2M of about 1\.9M cells · \d", f["now"]) and f["row"] == "build", f
    assert "snappy" not in f["text"].lower() and "gmsh" not in f["text"].lower()
    # a heartbeat moves nothing: the count and its total hold
    b = out["beat"]
    assert b["now"] == f["now"] and not b["note"], b
    d = out["done"]
    assert not d["live"] and d["said"] == said
    assert_clean(live, "a narrated run")


def test_a_run_that_does_not_narrate_still_shows_the_mesher_stage(live):
    out = live.evaluate("(async () => {" + SETUP + """
      Stage.ensureProc();
      ev({type:'stage', stage:'builder'});
      ev({type:'meshing', stage:'builder', engine:'snappy', budget_s:1800});
      ev({type:'mesh_stage', stage:'builder', key:'layers', label:'adding wall layers'});
      return line();
    })()""", timeout=60)
    # the build's first step and its caption, in the one format; the mesher's own label never reaches the card
    assert re.match(r"^Still getting the machine ready · \d", out["now"]), out
    assert out["steps"] == ["now:Getting the machine ready"] and out["said"] == []
    assert "snappy" not in out["text"].lower() and "Cube mesh (cut and snapped to the wall)" in out["text"]


def test_work_before_the_mesh_is_what_the_running_step_says(live):
    out = live.evaluate("(async () => {" + SETUP + """
      Stage.ensureProc();
      ev({type:'stage', stage:'builder'});
      ev({type:'narrate', stage:'builder', kind:'measure', text:'Measuring your part'});
      const measuring = line();
      ev({type:'narrate', stage:'builder', kind:'plan', text:'Planning the mesh'});
      const planning = line();
      ev({type:'meshing', stage:'builder', engine:'gmsh', budget_s:3600});
      return {measuring, planning, meshing: line()};
    })()""", timeout=60)
    assert re.match(r"^Still measuring your part · \d", out["measuring"]["now"]), out["measuring"]
    assert out["measuring"]["row"] == "design"
    assert re.match(r"^Still planning the mesh · \d", out["planning"]["now"]), out["planning"]
    assert out["meshing"]["now"] != out["planning"]["now"] and out["meshing"]["row"] == "build"
