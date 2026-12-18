# Responsibility: Verify the browser renders everything the backend publishes, live and on replay, identically.
from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.ui

# A renderer that records calls instead of drawing. Every method the dispatch may reach.
FAKE = """
const calls = [];
const R = new Proxy({}, { get: (_t, prop) => (...a) => calls.push([String(prop), ...a]) });
"""


def test_a_run_is_interpreted_into_the_cards_and_lanes_a_user_sees(live):
    out = live.evaluate(FAKE + """(async () => {
      const { dispatch } = await import('/static/js/core/events.js');
      let c = null;
      for (const ev of [
        {type:'attempt', n:1},
        {type:'stage', stage:'builder'},
        {type:'tool_call', stage:'builder', id:'c1', tool_name:'write_file'},
        {type:'tool_result', stage:'builder', tool_call_id:'c1', status:'success'},
        {type:'file', stage:'builder', display_path:'system/meshDict',
         byte_count:2418, operation:'created'},
        {type:'check', statement:'no stage of its own - it belongs to the open lane', ok:true},
        {type:'meshing', stage:'builder', engine:'cfmesh', budget_s:600},
        {type:'meshed', stage:'builder', cells:3907590},
        {type:'stage', stage:'executor'},
        {type:'check', stage:'executor', statement:'mesh is solvable', ok:true},
        {type:'verdict', stage:'reviewer', verdict:'PASS'},
        {type:'closing', text:'your mesh is ready'},
      ]) c = dispatch(ev, R, c);
      return {calls, cursor: c};
    })()""")
    calls = out["calls"]
    named = {c[0] for c in calls}
    assert {"attempt", "toolCall", "toolResult", "file", "startMesh", "endMesh", "check"} <= named

    assert next(c for c in calls if c[0] == "file")[3] == "2.4 KB", "a raw byte count reached a card"
    # the count travels as a number: the box says it in the engine's own word for one
    assert next(c for c in calls if c[0] == "endMesh")[1] == 3907590

    # A card with no stage of its own belongs to whichever lane is open.
    stray = next(c for c in calls if c[0] == "check" and "no stage of its own" in str(c[2]))
    assert stray[1] == "builder", "a card was filed under no lane"

    # The renderer sees every event first, with its stage: that is what moves a run from designing
    # to creating the mesh and which of the four rows it fills (core/run_rows.js)
    seen = [c for c in calls if c[0] == "seen"]
    assert len(seen) == 12 and seen[6][1]["type"] == "meshing" and seen[6][2] == "builder"
    assert not any(c[0] == "done" for c in calls), "the dispatch closed a row: the box decides that"

    # the verdict reaches its lane as a verdict, so the lane's mark can never contradict it
    verdict = next(c for c in calls if c[0] == "verdict")
    assert verdict[1] == "reviewer" and verdict[2] is True and "meets your brief" in verdict[3], \
        "a PASS was worded or toned as a failure"
    assert not any("closing" in str(c) for c in calls if c[0] != "seen"), \
        "`closing` drew a card - the result card owns that text"
    assert out["cursor"] == "reviewer"


def test_no_frame_the_backend_can_send_stops_the_timeline(live):
    out = live.evaluate(FAKE + """(async () => {
      const { dispatch } = await import('/static/js/core/events.js');
      const junk = [null, undefined, "a string", 42, {}, {type:7}, {type:'invented_next_year'},
                    {stage:'builder'}, {type:'check'}];
      let c = dispatch({type:'stage', stage:'builder'}, R, null);
      for (const bad of junk) c = dispatch(bad, R, c);
      c = dispatch({type:'check', stage:'builder', statement:'still rendering', ok:true}, R, c);
      return {names: calls.map(x => x[0]), cursor: c};
    })()""")
    assert "check" in out["names"], "a frame the UI did not understand stopped the stream"
    assert out["cursor"] == "builder", "an unusable frame moved the lane cursor"


def test_a_replayed_run_renders_exactly_as_the_live_one_did(live):
    out = live.evaluate(FAKE + """(async () => {
      const { dispatch } = await import('/static/js/core/events.js');
      const events = [
        {type:'stage', stage:'builder', seq:1},
        {type:'reasoning', stage:'builder', id:'r1', phase:'started', seq:2},
        {type:'reasoning', stage:'builder', id:'r1', phase:'completed', duration_ms:8400, seq:3},
        {type:'tool_call', stage:'builder', id:'c1', tool_name:'run_mesh', seq:4},
        {type:'tool_result', stage:'builder', tool_call_id:'c1', status:'success', seq:5},
        {type:'file', stage:'builder', display_path:'a', byte_count:9, operation:'created', seq:6},
        {type:'rationale', stage:'builder', conclusion:'ready', because:'gates passed', seq:7},
      ];
      const play = () => { calls.length = 0; let c = null;
        for (const ev of events) c = dispatch(ev, R, c);
        return JSON.parse(JSON.stringify(calls)); };
      const live = play(), replayed = play();
      return {same: JSON.stringify(live) === JSON.stringify(replayed), calls: live.length};
    })()""")
    assert out["same"], "a replayed run produced different renderer calls from the live one"
    assert out["calls"] >= 6


def test_the_browser_can_render_everything_the_backend_publishes(live, event_vocabulary):
    types, stages = event_vocabulary
    # The stage list plus one the browser has never been told about. EVERY stage the backend
    # ships today has a label, so without this the degradation path - the one that decides
    # whether adding a stage requires a UI change - is never exercised.
    stages = (*stages, "adaptive_refinement_sweep")
    out = live.evaluate(FAKE + """(async () => {
      const { dispatch, laneLabel } = await import('/static/js/core/events.js');
      const [types, stages] = __VOCABULARY__;
      const rendered = {};
      for (const t of types) {
        calls.length = 0;
        dispatch({type:t, stage:'builder', n:1, statement:'s', text:'t', ok:true,
                  actions:['did a thing'], query:'q', image:'AAAA', display_path:'p',
                  byte_count:1, operation:'created', id:'i', tool_call_id:'i',
                  tool_name:'tool', phase:'completed', conclusion:'c', because:'b',
                  engine:'e', budget_s:1, cells:2, verdict:'PASS'}, R, 'builder');
        rendered[t] = calls.filter(x => x[0] !== 'seen').length;
      }
      return {rendered, labels: Object.fromEntries(stages.map(s => [s, laneLabel(s)]))};
    })()""".replace("__VOCABULARY__", json.dumps([list(types), list(stages)])))

    # `closing` is held by the stream for the result card rather than drawn; `stage` opens a
    # lane; `mesh_partial` (an older run's frame of its mesh so far) is ignored on purpose - the
    # viewer shows a mesh only once it is delivered (2026-12-07). Everything else must put
    # something on screen.
    silent = [t for t, n in out["rendered"].items()
              if n == 0 and t not in ("closing", "stage", "mesh_partial")]
    assert not silent, (
        f"the backend publishes {sorted(silent)} and the browser draws nothing for them - "
        f"a user would see their run stall")

    rows = {"Checking your CAD", "Choosing the engine", "Designing the mesh", "Creating the mesh", "Reviewing the mesh"}
    for stage, label in out["labels"].items():
        assert label in rows, f"stage {stage!r} reaches the user as {label!r}, not one of the box's rows"
    assert out["labels"]["adaptive_refinement_sweep"] in rows, (
        "a stage the UI has no word for must join a row, not require a UI release")


def test_a_tool_call_is_labelled_tool_call_and_reasoning_fills_one_card(live):
    # What the label SAYS, read off the rendered page rather than the source. A stylesheet can
    # uppercase the tag, so the text a user sees is not always the text the template holds; the
    # console sets its labels in sentence case, so it reads "tool call".
    out = live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      Stage.mount();                       // a clean stage, in the page's own #stage element
      Stage.toolCall('builder', {id:'c1', tool_name:'write_case_file', status:'started'});
      const tag = document.querySelector('.e-tool .tag');
      const shown = getComputedStyle(tag).textTransform === 'uppercase'
                    ? tag.textContent.toUpperCase() : tag.textContent;

      // reasoning: three deltas against ONE id must leave ONE card holding the latest text
      Stage.reasoning('builder', {id:'r1', phase:'started', content:'Checking '});
      Stage.reasoning('builder', {id:'r1', phase:'started', content:'Checking the budget'});
      Stage.reasoning('builder', {id:'r1', phase:'completed', content:'Checking the budget.',
                                  duration_ms:8400});
      const cards = document.querySelectorAll('.e-think');
      return {shown, cards: cards.length,
              body: cards.length ? cards[cards.length-1].querySelector('.body').textContent : ''};
    })()""")
    assert out["shown"] == "tool call", f"a tool call is labelled {out['shown']!r}"
    assert out["cards"] == 1, f"streamed reasoning drew {out['cards']} cards instead of filling one"
    assert out["body"] == "Checking the budget."


def test_a_pending_job_says_it_is_waiting_for_a_worker(live):
    out = live.evaluate("""(async () => {
      const { waitingCopy } = await import('/static/js/core/state.js');
      return [
        waitingCopy({status:'pending', started_at:null, worker_wake_minutes:8}),
        waitingCopy({status:'queued', started_at:null, worker_wake_minutes:1}),
        waitingCopy({status:'pending', started_at:null}),
        waitingCopy({status:'running', started_at:'2026-09-28T00:00:00Z', worker_wake_minutes:8}),
        waitingCopy({status:'pending', started_at:'2026-09-28T00:00:00Z'}),
        waitingCopy(null),
      ];
    })()""")
    assert out[0] == "Waiting for a mesh machine to start (this can take up to 8 minutes)."
    assert out[1] == "Waiting for a mesh machine to start (this can take up to 1 minute)."
    assert out[2] == "Waiting for a mesh machine to start.", "no estimate on the wire: no invented number"
    assert out[3] == "" and out[4] == "" and out[5] == "", "a worker has it: the line steps aside"


def test_the_review_lane_never_shows_raw_json(live):
    # dev-areen 2026-10-30 (job 94b8c76d): the open Review lane showed the reviewer's tool arguments,
    # its tool results and its JSON drafts as they ran
    out = live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      Stage.mount();
      Stage.toolCall('reviewer', {id:'t1', tool_name:'zoom_to_region',
                                  arguments:{screen_x:0.52, screen_y:0.56, magnification:4}});
      Stage.toolResult('reviewer', {tool_call_id:'t1', status:'success', duration_ms:2100,
                                    result:[{type:'text', text:'Render crop at (0.52, 0.56)'}]});
      Stage.reasoning('reviewer', {id:'r1', phase:'completed', duration_ms:9400,
                                   content:'{"axis_key": "fea_detail", "finding": "fine", "cites": ["v-001"]}'});
      Stage.reasoning('reviewer', {id:'r2', phase:'completed', duration_ms:2600,
                                   content:'**Resubmitting corrected material** I need to cite the iso view.'});
      const lane = document.getElementById('stage').innerText;
      return {lane, tools: document.querySelectorAll('.e-tool').length,
              thoughts: document.querySelectorAll('.e-think').length};
    })()""")
    # owner, 3 Dec: the review row shows what the run decided - never a tool card or the model's own reasoning
    assert out["tools"] == 0 and out["thoughts"] == 0, out
    for raw in ('"screen_x"', "magnification", '"axis_key"', "{", "Render crop", "**", "Zoom to region",
                "I need to"):
        assert raw not in out["lane"], (raw, out["lane"])


def test_every_stage_the_backend_publishes_is_in_the_one_row_table(live, event_vocabulary):
    # THE ONE TABLE (core/run_rows.js): every route's stages map onto the same five rows, so a new
    # backend stage is one line there - and a stage left out would silently join whatever row is open
    _types, stages = event_vocabulary
    out = live.evaluate("""(async () => {
      const R = await import('/static/js/core/run_rows.js');
      const [stages] = __STAGES__;
      return {keys: R.ROW_KEYS, titles: R.ROWS.map(r => r.title),
              mapped: Object.fromEntries(stages.map(s => [s, R.STAGE_ROW[s] || null])),
              design: R.rowFor('builder', {type:'narrate', kind:'say'}, false),
              build: [R.rowFor('builder', {type:'meshing'}, false), R.rowFor('builder', {type:'note'}, true)],
              receipt: R.rowFor('builder', {type:'receipt'}, true)};
    })()""".replace("__STAGES__", json.dumps([list(stages)])))
    assert out["keys"] == ["repair", "engine", "design", "build", "review"]
    assert out["titles"] == ["Checking your CAD", "Choosing the engine", "Designing the mesh", "Creating the mesh", "Reviewing the mesh"]
    missing = [s for s, row in out["mapped"].items() if row not in out["keys"]]
    assert not missing, f"stages with no row in core/run_rows.js: {missing}"
    assert out["design"] == "design" and out["build"] == ["build", "build"] and out["receipt"] == "design"
