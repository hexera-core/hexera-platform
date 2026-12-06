# Responsibility: Verify a shell run seen in a real browser: "Creating the mesh" starts when the mesher starts, its
#                 steps read in plain words with their own numbers, a long run shows only its newest steps (the older
#                 ones open with the row), a count of known things reads exact ("140 of 227 faces"), and a frame of
#                 the mesh so far draws as a mesh being built.
# Boundaries: the console's own modules in the page, fed through the one event dispatch; only the partial route is
#             stood in for (engines/shell_progress publishes the events and frames this replays).
from __future__ import annotations

import base64
import json
import re
import struct

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

JOB = "shell-job"
KEY = "jobs/" + "a" * 64 + "/partial-shell-1.json"


def _frame() -> dict:
    """A frame as engines/shell_progress.frame_payload writes it: a flat 2 x 1 quad shell, in metres."""
    pts = [(x * 0.1, y * 0.1, 0.0) for y in (0, 1) for x in (0, 1, 2)]
    flat = [c for p in pts for c in p]
    polys = [4, 0, 1, 4, 3, 4, 1, 2, 5, 4]
    return {"kind": "polymesh", "mesh_units": "m", "cell_stats": None, "is_mesh": False, "partial": True,
            "stage": "shell",
            "patches": [{"name": "shell", "type": "wall", "face_count": 2,
                         "points_b64": base64.b64encode(struct.pack(f"<{len(flat)}f", *flat)).decode(),
                         "polys_b64": base64.b64encode(struct.pack(f"<{len(polys)}I", *polys)).decode()}]}


SETUP = """
  const { Stage } = await import('/static/js/render/stage.js');
  const { dispatch } = await import('/static/js/core/events.js');
  const { set: setState } = await import('/static/js/core/state.js');
  Stage.mount(); Stage.ensureProc();
  setState.jobId(__JOB__);
  const FRAME = __FRAME__;
  const real = window.fetch.bind(window);
  window.fetch = (u, o) => String(u).includes('/mesh/partial')
    ? Promise.resolve(new Response(JSON.stringify(FRAME), {status: 200, headers: {'Content-Type': 'application/json'}}))
    : real(u, o);
  let cur = null;
  const ev = (e) => { cur = dispatch(e, Stage, cur); };
  // what engines/shell_progress.watched publishes for one noted step: the mesher's stage and its line
  const step = (key, kind, text, extra) => { ev({type:'mesh_stage', stage:'builder', key, label:key});
    ev({type:'narrate', stage:'builder', kind, text, ...(extra || {})}); };
  const settle = (ms) => new Promise((r) => setTimeout(r, ms));
  const shown = (li) => getComputedStyle(li).display !== 'none';
  // THE ONE CAPTION (core/run_format): inside the running step on "Creating the mesh", under the facts elsewhere
  const view = () => { const l = [...document.querySelectorAll('.proc .rr-live, .proc .rs-live')]
      .find(e => !e.hidden && e.querySelector('.rr-now'));
    const lis = [...document.querySelectorAll('[data-row=build] .rr-steps li')];
    return { now: l ? l.querySelector('.rr-now').textContent : '', row: l ? l.closest('.tl-node').dataset.row : '',
      design: document.querySelector('[data-row=design]').className,
      shown: lis.filter(shown).map(li => (li.querySelector('.rs-t') || li).textContent),
      all: lis.filter(li => li.querySelector('.rs-t')).length,
      // the mesher's own words, folded under the row (they open with it)
      folded: [...document.querySelectorAll('[data-row=build] .tl-inner .e-info')].map(e => e.textContent.trim()),
      card: [...document.querySelectorAll('[data-row=build] .rr-said')].map(e => e.textContent).join('') }; };
"""


def _script(body: str) -> str:
    return ("(async () => {" + SETUP + body + "})()").replace("__JOB__", json.dumps(JOB)).replace(
        "__FRAME__", json.dumps(_frame())).replace("__KEY__", json.dumps(KEY))


def test_a_shell_run_says_its_steps_under_creating_the_mesh(live):
    out = live.evaluate(_script("""
      ev({type:'stage', stage:'builder'});
      ev({type:'narrate', stage:'builder', kind:'say', text:'The holes get finer elements.'});
      const designing = view();
      ev({type:'narrate', stage:'builder', kind:'machine', text:'Meshing on this machine (8 cores)'});
      ev({type:'meshing', stage:'builder', engine:'gmsh', budget_s:2400});
      step('midsurface', 'measure', 'Making the mid-surface');
      step('sizing', 'refine', 'Setting the element sizes: about 9,400 elements planned');
      step('shell_faces', 'refine', 'Meshing the faces', {n:140, of:227, unit:'faces'});
      const faces = view();
      step('shell_first', 'refine', 'First mesh done: 9,412 elements, 96% quads');
      step('shell_more', 'check', 'Using the time left for more quality passes (until about 40 min into creating the mesh)');
      step('shell_quality', 'check', 'Quality pass 1: worst warpage 18.2°, 99.6% of elements within 15°');
      step('shell_quality', 'check', 'Quality pass 4: worst warpage 14.1°, 99.8% of elements within 15°');
      const long = view();
      document.querySelector('[data-row=build] .tl-name').click();
      const opened = view();
      return {designing, faces, long, opened};
    """), timeout=60)
    assert out["designing"]["row"] == "design"
    f = out["faces"]
    assert f["row"] == "build"
    # the faces counted against their total, an exact count (no "about"), under the step it belongs to
    assert re.match(r"^Meshing the faces · 140 of 227 faces · \d", f["now"]), f
    assert f["shown"] == ["Getting the machine ready", "Meshing the surface"], f
    long = out["long"]
    # a long run shows the same five steps as every route, as far as it went - never a line per mesher step
    assert long["all"] == 3
    assert long["shown"] == ["Getting the machine ready", "Meshing the surface", "Improving the elements"], long
    # WORD-tmp3: the quality passes are ONE caption, moved on in place (pass 4 replaces pass 1)
    assert re.match(r"^Quality pass 4: worst warpage 14\.1°, 99\.8% of elements within 15° · \d", long["now"]), long
    assert "Quality pass 1" not in long["card"] and "uality pass 1" not in long["now"], long
    # opened, the mesher's own words are there in order, each once
    o = out["opened"]
    assert o["shown"] == long["shown"], o
    assert o["folded"][:3] == ["Meshing on this machine (8 cores)", "Making the mid-surface",
                               "Setting the element sizes: about 9,400 elements planned"], o["folded"]
    assert "First mesh done: 9,412 elements, 96% quads" in o["folded"] and len(o["folded"]) == len(set(o["folded"]))
    assert_clean(live, "a shell run's steps")


def test_an_estimate_still_reads_about(live):
    out = live.evaluate(_script("""
      ev({type:'stage', stage:'builder'});
      ev({type:'meshing', stage:'builder', engine:'snappy', budget_s:1800});
      ev({type:'narrate', stage:'builder', kind:'fill', text:'Filling the volume', n:1230000, of:1900000, unit:'cells'});
      return view();
    """), timeout=60)
    # a planned count is an estimate, and says so
    assert re.match(r"^Filling the volume · 1\.2M of about 1\.9M cells · \d", out["now"]), out


def test_a_shell_frame_draws_as_a_mesh_being_built(live):
    out = live.evaluate(_script("""
      ev({type:'stage', stage:'builder'});
      ev({type:'narrate', stage:'builder', kind:'machine', text:'Meshing on this machine (8 cores)'});
      ev({type:'meshing', stage:'builder', engine:'gmsh', budget_s:2400});
      ev({type:'mesh_partial', stage:'builder', phase:'shell', object_key:__KEY__});
      await settle(2500);
      const box = document.getElementById('mesh-partial-' + __JOB__);
      return {panel: !!box, caption: box ? box.querySelector('.v-count').textContent : '',
              downloads: box ? box.querySelectorAll('.v-dl,.v-dlbtn,.rp-dl').length : -1};
    """.replace("__JOB__", json.dumps(JOB))), timeout=120)
    assert out["panel"] and out["downloads"] == 0, out
    assert out["caption"] == "Mesh being built · not the finished mesh", out
    assert_clean(live, "a shell run's frame")


def test_a_line_another_row_says_is_not_said_again_under_creating(live):
    # WORD-tmp3 (S09-15): the design's y+ line came again under "Creating the mesh"
    out = live.evaluate(_script("""
      const said = 'From your flow conditions: y+ of about 50 on the walls.';
      ev({type:'stage', stage:'builder'});
      ev({type:'narrate', stage:'builder', kind:'say', text:said});      // said while designing
      ev({type:'meshing', stage:'builder', engine:'snappy', budget_s:1800});
      ev({type:'narrate', stage:'builder', kind:'say', text:said});
      const lines = (k) => [...document.querySelectorAll(`[data-row=${k}] .rr-said li, [data-row=${k}] .rr-said .rr-line`)]
        .map(e => e.textContent.trim());
      return {design: lines('design'), build: lines('build'),
              all: [...document.querySelectorAll('.proc')].map(p => p.textContent.split(said).length - 1)[0]};
    """), timeout=60)
    assert out["design"].count("From your flow conditions: y+ of about 50 on the walls.") == 1, out
    assert "From your flow conditions: y+ of about 50 on the walls." not in out["build"], out
    assert out["all"] == 1, out
    assert_clean(live, "a line said on two rows")
