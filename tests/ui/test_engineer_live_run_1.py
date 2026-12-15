# Responsibility: Verify the console side of the live run 1 fixes (15 Dec): the AI mesh engineer's plan draws no old
# "Mesh plan" card and keeps Proceed in the bar when a plan waits for it; the engineer's closing report reads as it
# wrote it - paragraphs and real bullets, no "Needs a look" over a passed mesh; the panel and the chat round a measured
# figure the same way (1.065 -> 1.07 on both).
# Boundaries: the page's own modules (ui/js/render/stage.js, render/outcome.js, viewer/result_panel.js,
# realtime/stream.js) in the WSL Chrome; no server behind them.
from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.ui

REPORT = ("The plate is meshed with 20,402 quadratic tetrahedra (10-node), which have 36,016 nodes.\n"
          "- **Plate:** median element size 1.67 mm against the 2 mm target.\n"
          "- **Holes:** 0.60 mm against the 0.6 mm target.\n\n"
          "One change from the plan: the holes grade back over 4.5 mm.\n"
          "Mesh generation completed successfully.\n"
          "Engine: Tetrahedral or shell mesh\n"
          "Size: 20,402 elements, built on the standard machine.\n"
          "Your part: 60 x 4 x 60 mm; the mesh: 60 x 4 x 60 mm.\n"
          "Verdict: passed")


def test_the_engineers_plan_draws_no_old_card_and_keeps_proceed_in_the_bar(live):
    got = live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      window.__go = 0;
      const brief = {purpose: 'structural', engine: 'gmsh', engine_label: 'tetrahedral or shell mesh',
                     input_kind: 'solid-body', dimensionality: '3D',
                     checks: [{status: 'pass', label: 'Tetrahedral or shell mesh can mesh this part'}],
                     mesh_plan: {engineer: true, plan: 'Holes 0.6 -> 1.2 mm'}, proceed_ask: 'Press Proceed to build.'};
      Stage.brief(brief, null, null, () => { window.__go += 1; });
      const cards = document.querySelectorAll('.req-card').length;
      const bar = document.getElementById('plan-bar'), go = bar && bar.querySelector('.rc-go');
      const shown = !!(go && !go.hidden);
      if (go) go.click();
      // the same plan with nothing waiting for Proceed: no bar at all
      Stage.brief({...brief, proceed_ask: undefined}, null, null, () => {});
      return {cards, shown, pressed: window.__go, barAfter: !!document.getElementById('plan-bar'),
              text: document.getElementById('cc') ? document.getElementById('cc').innerText : ''};
    })()""")
    assert got["cards"] == 0 and "tetrahedral or shell mesh" not in got["text"].lower(), got
    assert got["shown"] and got["pressed"] == 1, got
    assert got["barAfter"] is False, got


def test_the_engineers_report_reads_as_written_with_real_bullets(live):
    got = live.evaluate("""(async () => {
      const { outcomeHtml } = await import('/static/js/render/outcome.js');
      const box = document.createElement('div');
      box.innerHTML = outcomeHtml(__R__, {engineer: true});
      const other = document.createElement('div');
      other.innerHTML = outcomeHtml(__R__, {});
      // (the page writes "1.67 mm" with a non-breaking space: read with plain spaces)
      const plain = (t) => t.replace(/\u00a0/g, ' ');
      return {bullets: [...box.querySelectorAll('ul.oc-report li')].map((li) => plain(li.innerText)),
              look: box.innerText.includes('Needs a look'), lead: plain(box.querySelector('p.oc-report').innerText),
              flat: box.innerText.includes('nodes. - Plate'), otherLook: other.innerText.includes('Needs a look')};
    })()""".replace("__R__", json.dumps(REPORT)))
    assert got["bullets"] == ["Plate: median element size 1.67 mm against the 2 mm target.",
                              "Holes: 0.60 mm against the 0.6 mm target."], got
    assert not got["look"] and not got["flat"], got
    assert got["lead"].startswith("The plate is meshed with 20,402"), got
    # a closing that is not the engineer's keeps its own reading
    assert got["otherLook"], got


def test_the_result_says_whose_report_it_is_to_the_stage(live):
    got = live.evaluate("""(async () => {
      const { terminalResult } = await import('/static/js/realtime/stream.js');
      return [terminalResult({status: 'succeeded', final_result: {lead_by: 'mesh_engineer'}}, 'x').leadBy,
              terminalResult({status: 'succeeded'}, 'x').leadBy];
    })()""")
    assert got == ["mesh_engineer", ""], got


def test_the_panel_and_the_chat_round_a_figure_the_same_way(live):
    got = live.evaluate("""(async () => {
      const { keyNumbers } = await import('/static/js/viewer/result_panel.js');
      const { roundNumbers } = await import('/static/js/render/outcome.js');
      const rows = keyNumbers({fea: {panel: {elements: 44874, size_min_mm: 0.409, size_median_mm: 1.065,
                                             size_max_mm: 3.309, worst_shape: 0.2385, growth_max: 1.805}}});
      const sizes = rows.find((r) => r.k === 'Element sizes'), growth = rows.find((r) => r.k === 'Growth');
      const plain = (t) => String(t).replace(/\u00a0/g, ' ');
      return {median: plain(sizes.sub), growth: plain(growth.v), chat: plain(roundNumbers('median 1.065 mm, growth 1.805'))};
    })()""")
    assert got["median"] == "median 1.07 mm", got
    assert got["growth"] == "1.81×", got
    assert got["chat"] == "median 1.07 mm, growth 1.81", got


# --------------------------------------------------------------------- A. a finished run's conversation stays live
def test_a_run_reopened_while_it_runs_takes_the_next_word_when_it_ends(live, base_url):
    # Areen's propeller run (15 Dec): a 14-minute run ended with the box locked on "Upload a new part", and only a
    # reopen from the Runs list let him type. A page that came back to the run while it was going never held its
    # conversation again, so the end read it as a run opened by a link.
    from test_run_in_chat import READ, _job, _reload
    job, session = "lr1-prop", "lr1-sess-prop"
    said = [{"role": "assistant", "content": "Got your part."}, {"role": "user", "content": "Proceed", "job_id": job}]
    cfg = {"jobs": {job: _job(job, session)}, "history": {session: {"session_id": session, "job_id": job,
                                                                     "messages": said}},
           "replies": [{"session_id": session, "reply": "Here is what the mesh did at the tips."}]}
    _reload(live, base_url, cfg, job, ready="document.querySelector('#cc .proc')")
    during = live.evaluate(READ)
    assert not during["disabled"], during                       # a word can go to the run while it builds
    live.evaluate("""(() => { Object.assign(window.__RB.jobs['__J__'],
      {status: 'succeeded', ended_at: new Date().toISOString()}); })()""".replace("__J__", job))
    live.wait_for("document.querySelector('#cc .proc.done')", timeout=30, what="the run to end")
    live.wait_for("!document.getElementById('chat-input').disabled", timeout=10, what="the box to open")
    after = live.evaluate("""(async () => {
      const st = await import('/static/js/core/state.js');
      return {session: st.get.sessionId(), placeholder: document.getElementById('chat-input').placeholder};
    })()""")
    assert after["session"] == session and "Upload a new part" not in after["placeholder"], after


def test_a_run_started_here_keeps_its_conversation_to_the_end(live):
    # however the page's own session was lost on the way, the run knows its conversation, and that takes the next word
    from test_run_in_chat import _job, _stub, _talk
    job, session = "lr1-live", "lr1-sess-live"
    cfg = {"jobs": {job: _job(job, session)},
           "history": {session: {"session_id": session, "job_id": job, "messages": []}},
           "replies": [{"session_id": session, "done": True, "job_id": job, "reply": "queued"}]}
    live.evaluate(_stub(cfg))
    _talk(live, session, ["Here is the plan."])
    live.evaluate("""(async () => { const c = await import('/static/js/shell/composer.js'); await c.say('Proceed'); })()""",
                  timeout=30)
    live.wait_for("document.querySelector('#cc .proc')", what="the run box")
    live.evaluate("""(async () => {
      const st = await import('/static/js/core/state.js');
      st.set.sessionId(null);                                  // lost on the way, as the propeller run's page was
      Object.assign(window.__RB.jobs['__J__'], {status: 'succeeded', ended_at: new Date().toISOString()});
    })()""".replace("__J__", job))
    live.wait_for("document.querySelector('#cc .proc.done')", timeout=30, what="the run to end")
    live.wait_for("!document.getElementById('chat-input').disabled", timeout=10, what="the box to open")
    got = live.evaluate("""(async () => (await import('/static/js/core/state.js')).get.sessionId())()""")
    assert got == session


# ------------------------------------------------------- B. a CAD file in a finished conversation is the next part
UPLOAD_STUB = r"""(() => {
  const real = window.fetch.bind(window);
  window.fetch = (u, o) => {
    if (String(u).includes('/api/v1/upload/step-file')) {
      const f = o && o.body && o.body.get ? o.body.get('file') : null;
      window.__UP = f ? f.name : '?';
      return Promise.resolve(new Response(JSON.stringify({detail: 'stood in'}),
        {status: 400, headers: {'Content-Type': 'application/json'}}));
    }
    return real(u, o);
  };
})();"""


def test_a_cad_file_in_a_finished_conversation_starts_the_next_part(live):
    # Areen's propeller run (15 Dec): a file attached after the run was refused ("The run has already started")
    live._send("Page.addScriptToEvaluateOnNewDocument", {"source": UPLOAD_STUB})
    got = live.evaluate("""(async () => {
      const st = await import('/static/js/core/state.js');
      const C = await import('/static/js/shell/composer.js');
      const A = await import('/static/js/shell/attach.js');
      const stp = () => new File(['ISO-10303-21;'], 'apc1238.stp');
      st.set.sessionId('s-prop'); st.beginRun('j-prop', {sessionId: 's-prop'}); st.set.jobStatus('running');
      const during = C.newPartFrom([stp()]);                    // a run going: not the next part
      st.set.jobStatus('succeeded');
      const picture = C.newPartFrom([new File(['x'], 'shot.png', {type: 'image/png'})]);   // a picture stays one
      A.take('chat', [stp()]);                                   // the paper-clip, as he attached it
      return {during, picture};
    })()""")
    assert got == {"during": False, "picture": False}, got
    # the fresh page (as New run opens) uploads the part at once
    live.wait_for("window.__UP === 'apc1238.stp'", timeout=30, what="the next part to be uploaded on a fresh page")
    left = live.evaluate("""(async () => (await import('/static/js/core/state.js')).get.sessionId())()""")
    assert left is None
