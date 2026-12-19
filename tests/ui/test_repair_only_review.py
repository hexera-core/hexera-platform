# Responsibility: Verify, in a real browser, a "Repair CAD only" run whose repair waits for approval: the header says
#                 "Waiting for your review" (never "Repair failed"), the review screen opens on the waiting change with
#                 before/after and "how far faces moved", approving and finishing posts the answers and says the
#                 repaired STEP follows, keeping the original says so - and the plan card of such a run is a repair
#                 plan, not a mesh plan.
# Boundaries: the console's own modules in the page; the review and surfaces routes are stood in for with the API's
#             shapes (api/v1/repair_review.py, api/v1/simulation.get_repair_surfaces). It reads the DOM, never pixels.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

JOB = "77777777-7777-4777-b777-777777777777"
SESSION = "repair-only-session"


def _skin() -> dict:
    from meshpipeline.cad.stl_io import _box_triangles
    from meshpipeline.render.viewer_pack import stl_response
    resp = stl_response({"skin": _box_triangles((0.0, 0.0, 0.0), (1.0, 0.5, 0.5))}, {}, "m")
    resp.update(is_mesh=False, cell_count=0)
    return resp


def _review() -> dict:
    """The park a repair-only run of 0057_00578564 leaves: one change to the whole part, 0.921 mm, over 0.1 mm -
    the item pipeline/repair_result.review_items mints, as the review route serves it."""
    item = {"id": "item-1", "group_key": "change_review:whole_part", "defect_code": "whole_part",
            "severity": "warning", "entity_type": "part", "entity_index": 0, "fingerprint": "whole_part",
            "measurements": {"change_mm": 0.921, "allowed_change_mm": 0.1, "volume_ratio": 1.0, "size_ratio": 1.0},
            "message": "The repair changed your part by up to 0.921 mm overall, more than is applied without your "
                       "approval", "origin": "change_review", "pairing_key": "", "state": "open", "decision": None,
            "proposal": {"op": "accept_change", "targets": ["whole_part"], "source": "repair"}, "camera": {}}
    return {"job_id": JOB, "status": "open", "geometry_session_id": SESSION, "decided": 0, "open": 1,
            "groups": [{"group_key": item["group_key"], "defect_code": "whole_part", "proposed_op": "accept_change",
                        "count": 1, "sampled_item_ids": ["item-1"], "apply_all_allowed": True, "items": [item]}]}


PRELUDE = """
const REVIEW = __REVIEW__, SKIN = __SKIN__;
const b64 = (f) => { const u = new Uint8Array(f.buffer); let s = ''; for (const c of u) s += String.fromCharCode(c); return btoa(s); };
const after = JSON.parse(JSON.stringify(SKIN));
after.patches.forEach((p) => { const n = atob(p.positions_b64).length / 12; const d = new Float32Array(n);
  for (let i = 0; i < n; i++) d[i] = (i % 5) * 0.3; p.deviation_b64 = b64(d); });
window.__calls = [];
const real = window.fetch.bind(window);
const json = (b, status = 200) => new Response(JSON.stringify(b), {status, headers: {'Content-Type': 'application/json'}});
window.fetch = (u, o) => {
  const s = String(u), m = (o && o.method) || 'GET';
  if (s.includes('/check/skin')) return Promise.resolve(json(SKIN));
  if (s.includes('/repair/surfaces')) return Promise.resolve(json({original: SKIN, repaired: after,
    deviation: {allowed_mm: 0.1, max_mm: 0.921, measured: true}}));
  if (s.endsWith('/review/decision')) {
    const body = JSON.parse(o.body); window.__calls.push({url: s, body});
    return Promise.resolve(json({kind: body.action === 'accept' ? 'accepted' : 'left'}));
  }
  if (s.endsWith('/review/run')) { window.__calls.push({url: s, body: null});
    return Promise.resolve(json({job_id: 'j', status: 'pending', directives: 1}, 202)); }
  if (s.endsWith('/review')) return Promise.resolve(json(REVIEW));
  return real(u, o);
};
"""


def _prelude() -> str:
    return PRELUDE.replace("__REVIEW__", json.dumps(_review())).replace("__SKIN__", json.dumps(_skin()))


def test_a_waiting_repair_only_run_says_waiting_for_your_review_never_repair_failed(live):
    out = live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      Stage.mount(); Stage.ensureProc(); Stage.repairOnly();
      const title = () => document.querySelector('.proc-title').textContent;
      Stage.showCancel();
      const cancel = () => !document.querySelector('#proc-cancel').hidden;
      Stage.awaitingReview(true);
      const waiting = {title: title(), cls: document.querySelector('.proc').className, cancel: cancel()};
      // the review answered: the same job runs on, under its running title, and can be cancelled again
      Stage.awaitingReview(false, {live: true});
      return {waiting, running: title(), cancel: cancel()};
    })()""")
    assert out["waiting"]["title"] == "Waiting for your review", out
    assert "r-review" in out["waiting"]["cls"] and "r-fail" not in out["waiting"]["cls"]
    assert not out["waiting"]["cancel"], "nothing runs while it waits: no Cancel run"
    assert out["running"] == "Repairing your CAD"
    assert out["cancel"], "a run that resumed after its review can be cancelled without a reload"


def test_the_closed_chat_box_follows_the_run_but_never_another_conversations_box(live):
    out = live.evaluate("""(async () => {
      const C = await import('/static/js/shell/composer.js');
      const box = document.getElementById('chat-input');
      const ph = () => box.placeholder;
      C.holdForRun();                                     // the run's own box, closed for it
      const seen = [];
      C.promptForRun(C.REVIEW_WAITING); seen.push(ph());  // parked
      C.promptForRun(C.RUN_GOING); seen.push(ph());       // a repair + mesh run resumed: no stale review prompt
      C.promptForRun(C.REPAIR_GOING); seen.push(ph());
      // a box asking something else is left alone
      C.setPlaceholder('Finish on the panel →');
      const other = C.promptForRun(C.REPAIR_GOING);
      seen.push(ph());
      // a box open for a reply (a later upload's conversation) is left alone
      C.enableInput(); C.setPlaceholder('Type your reply…');
      const open = C.promptForRun(C.REPAIR_GOING);
      seen.push(ph());
      return {seen, other, open};
    })()""")
    assert out["seen"] == ["Waiting for your review…", "Generating the mesh…", "Repairing your CAD…",
                           "Finish on the panel →", "Type your reply…"], out
    assert out["other"] is False and out["open"] is False


def test_more_than_three_like_changes_are_answered_as_approvals_never_as_fixes(live):
    review = _review()
    g = review["groups"][0]
    base = g["items"][0]
    g["items"] = [{**base, "id": f"item-{n}", "fingerprint": f"f{n}",
                   "measurements": {**base["measurements"], "change_mm": 0.2 + n / 10}} for n in range(1, 6)]
    g["count"] = 5
    review["open"] = 5
    prelude = PRELUDE.replace("__REVIEW__", json.dumps(review)).replace("__SKIN__", json.dumps(_skin()))
    live.evaluate("(async () => {" + prelude + """
      const { openReview } = await import('/static/js/review/review.js');
      window.__done = [];
      await openReview('""" + JOB + """', {onRun: (r) => window.__done.push(r)});
    })()""")
    live.wait_for("!!document.querySelector('.rv .rv-item')", what="the sampled change")
    live.evaluate("document.querySelector('.rv-do').click()")
    live.wait_for("!!document.querySelector('.rv-fixall')", what="the screen for the rest")
    out = live.evaluate("""({
      panel: document.querySelector('.rv-panel').textContent,
      buttons: [...document.querySelectorAll('.rv-controls button')].map(b => b.textContent.trim()),
    })""")
    assert "4 more changes like these" in out["panel"], out
    assert out["buttons"][0] == "Approve the other 4 changes", out
    assert not any(w in out["panel"] for w in ("Fix all", "Leave the rest", "sample")), out
    live.evaluate("document.querySelector('.rv-fixall').click()")
    live.wait_for("/That is every change/.test(document.querySelector('.rv-panel').textContent)", what="the end")
    calls = live.evaluate("window.__calls")
    assert [(c["body"] or {}).get("action") for c in calls] == ["accept", "apply_all"], calls
    live.evaluate("document.querySelector('.rv-run').click()")
    live.wait_for("window.__done.length === 1", what="the run resumed")
    assert "repaired STEP will be ready" in live.evaluate("window.__done[0].said")
    assert_clean(live, "the change group screen")


def test_the_review_of_a_waiting_change_shows_before_after_and_how_far_faces_moved_and_approving_finishes(live):
    live.evaluate("(async () => {" + _prelude() + """
      const { openParked } = await import('/static/js/review/review.js');
      window.__done = [];
      const anchor = document.createElement('div'); document.body.appendChild(anchor);
      const el = await openParked('""" + JOB + """', anchor, {onRun: (r) => window.__done.push(r)});
      window.__parked = el.textContent;
      el.querySelector('button').click();
    })()""")
    live.wait_for("!!document.querySelector('.rv .rv-item')", what="the waiting change")
    out = live.evaluate("""({
      parked: window.__parked,
      title: document.querySelector('.rv-title').textContent,
      item: document.querySelector('.rv-item').textContent,
      buttons: [...document.querySelectorAll('.rv-controls button')].map(b => b.textContent.trim()),
      redirect: !!document.querySelector('.rv-redirect'),
      run: document.querySelector('.rv-run').textContent,
      rail: document.querySelector('.rv-rail').textContent,
    })""")
    assert "more than we apply without your approval" in out["parked"] and "Review the changes" in out["parked"]
    assert out["title"] == "Review the changes to your part"
    assert "the whole part" in out["item"] and "0.921 mm" in out["item"]
    assert out["buttons"] == ["Approve this change", "Keep my original"]
    assert not out["redirect"], "a waiting change has no 'try this instead'"
    assert out["run"] == "Finish review" and "1 change" in out["rail"]
    # BEFORE / AFTER and HOW FAR FACES MOVED, on the same view
    live.wait_for(f"window._vdbg && window._vdbg['review:{JOB}'] && window._vdbg['review:{JOB}'].moved()",
                  what="the movement colouring")
    # THE SWITCHES ANSWER A REAL MOUSE (slug crsv5rv): vtk listens on the view, and a press that reached it captured
    # the pointer there, so the click landed on the view and no switch answered. A script's .click() never showed it.
    def press(v: str) -> None:
        box = live.evaluate(f"""(() => {{ const r = document.querySelector('.rv-ba .rpv-opt[data-v="{v}"]')
          .getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }})()""")
        live.click(*box)
        live.settle(0.3)

    opts = live.evaluate("[...document.querySelectorAll('.rv-ba .rpv-opt')].map(b => b.textContent)")
    assert opts == ["Before", "After", "How far faces moved"], opts
    press("moved")
    view = live.evaluate("""(() => {
      const v = window._vdbg['review:__J__'], dev = document.querySelector('.rv-dev');
      return {beforeAfter: v.beforeAfter(), coloured: v.coloured(), legend: !dev.hidden, legendText: dev.textContent,
              pressed: document.querySelector('.rv-ba .rpv-opt[data-v="moved"]').getAttribute('aria-pressed')};
    })()""".replace("__J__", JOB))
    assert view["pressed"] == "true", view
    assert view["beforeAfter"] and view["coloured"] and view["legend"], view
    assert "review over 0.1 mm" in view["legendText"] and "largest 0.921 mm" in view["legendText"]
    press("before")
    assert live.evaluate(f"!window._vdbg['review:{JOB}'].coloured() && document.querySelector('.rv-dev').hidden")
    # APPROVE, then FINISH: the answer and the run are posted, and the chat says the repaired STEP follows
    live.evaluate("document.querySelector('.rv-do').click()")
    live.wait_for("/That is every change/.test(document.querySelector('.rv-panel').textContent)", what="the end")
    live.evaluate("document.querySelector('.rv-run').click()")
    live.wait_for("window.__done.length === 1", what="the run resumed")
    calls = live.evaluate("window.__calls")
    assert [(c["url"].rsplit("/", 1)[-1], (c["body"] or {}).get("action")) for c in calls] == [
        ("decision", "accept"), ("run", None)]
    said = live.evaluate("window.__done[0].said")
    assert "repaired STEP will be ready" in said, said
    assert_clean(live, "the change review")


def test_keeping_the_original_says_the_file_stays_as_it_was(live):
    live.evaluate("(async () => {" + _prelude() + """
      const { openReview } = await import('/static/js/review/review.js');
      window.__done = [];
      await openReview('""" + JOB + """', {onRun: (r) => window.__done.push(r)});
    })()""")
    live.wait_for("!!document.querySelector('.rv .rv-item')", what="the waiting change")
    live.evaluate("document.querySelector('.rv-leave').click()")
    live.wait_for("/That is every change/.test(document.querySelector('.rv-panel').textContent)", what="the end")
    live.evaluate("document.querySelector('.rv-run').click()")
    live.wait_for("window.__done.length === 1", what="the run resumed")
    assert live.evaluate("window.__calls[0].body.action") == "leave"
    assert "Keeping your original file" in live.evaluate("window.__done[0].said")


LOST = ("The repaired part you reviewed is no longer stored, so we can't apply it. Your original file is unchanged. "
        "Run the repair again to get a fresh result to review.")


def test_approving_a_repair_that_is_no_longer_stored_says_so_and_offers_a_fresh_run_never_starts_one(live):
    """api/v1/repair_review.run_review answers 410 when the held repair an approval names is gone
    (application/repair_held.py): the review says so in plain words, stays open so the original can still be kept,
    and the page is told to offer a fresh run - nothing is resumed or re-run for the person."""
    from meshpipeline.application.repair_held import LOST_TEXT
    assert LOST_TEXT == LOST
    lost = _prelude().replace(
        "return Promise.resolve(json({job_id: 'j', status: 'pending', directives: 1}, 202)); }",
        # the approval meets the 410; keeping the original afterwards resumes the run
        "return Promise.resolve(window.__calls.filter(c => c.url.endsWith('/review/run')).length === 1"
        " ? json({detail: " + json.dumps(LOST) + "}, 410)"
        " : json({job_id: 'j', status: 'pending', directives: 1}, 202)); }")
    live.evaluate("(async () => {" + lost + """
      const { openParked } = await import('/static/js/review/review.js');
      window.__done = []; window.__lost = [];
      const anchor = document.createElement('div'); document.body.appendChild(anchor);
      const el = await openParked('""" + JOB + """', anchor,
        {onRun: (r) => window.__done.push(r), onLost: (r) => window.__lost.push(r)});
      el.querySelector('button').click();
    })()""")
    live.wait_for("!!document.querySelector('.rv .rv-item')", what="the waiting change")
    live.evaluate("document.querySelector('.rv-do').click()")
    live.wait_for("/That is every change/.test(document.querySelector('.rv-panel').textContent)", what="the end")
    live.evaluate("document.querySelector('.rv-run').click()")
    live.wait_for("window.__lost.length === 1", what="the page told the repair is gone")
    out = live.evaluate("""({note: document.querySelector('.rv-note').textContent, open: !!document.querySelector('.rv'),
      done: window.__done.length, lost: window.__lost[0].said,
      runEnabled: !document.querySelector('.rv-run').disabled,
      calls: window.__calls.map(c => c.url.split('/').pop())})""")
    assert out["note"] == LOST and out["lost"] == LOST, out
    assert out["open"] and out["done"] == 0, "nothing resumed: the review stays open and no run started"
    assert out["calls"] == ["decision", "run"], out
    assert out["runEnabled"], "the review can still be finished another way (keep the original)"
    # THE ONE ANSWER LEFT: keep the original - every approved change is answered "keep", and the run resumes
    panel = live.evaluate("document.querySelector('.rv-panel').textContent")
    assert "no longer stored" in panel and "Keep my original" in panel, panel
    live.evaluate("document.querySelector('.rv-keep-lost').click()")
    live.wait_for("window.__done.length === 1", what="the run resumed with the original")
    calls = live.evaluate("window.__calls")
    assert [(c["url"].rsplit("/", 1)[-1], (c["body"] or {}).get("action")) for c in calls] == [
        ("decision", "accept"), ("run", None), ("decision", "leave"), ("run", None)], calls
    assert "Keeping your original file" in live.evaluate("window.__done[0].said")
    assert not live.evaluate("!!document.querySelector('.rv')"), "the review closed once the run resumed"
    assert_clean(live, "an approved repair that is gone")


def test_a_reload_after_an_approved_review_shows_the_re_runs_closing_not_the_parks(live):
    # slug crsv5rv: the log holds the park's closing and then the re-run's; the replay stopped at the first
    out = live.evaluate("""(async () => {
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => String(u).includes('/ws-ticket') || String(u).includes('/ticket')
        ? Promise.resolve(new Response(JSON.stringify({ticket: 't'}), {status: 200, headers: {'Content-Type': 'application/json'}}))
        : real(u, o);
      const frames = [{type: 'closing', seq: 2, text: 'waiting for your review'},
                      {type: 'note', seq: 3, stage: 'builder', text: 'again', tone: 'info'},
                      {type: 'closing', seq: 4, text: 'Your CAD was repaired'}];
      // a socket like the server's: frames one at a time, none after the page closes it, closed after the last
      window.WebSocket = class { constructor() { this.closed = false; let i = 0;
          const next = () => { if (this.closed) return;
            if (i < frames.length) { this.onmessage && this.onmessage({data: JSON.stringify(frames[i++])}); setTimeout(next, 10); }
            else { this.closed = true; this.onclose && this.onclose(); } };
          setTimeout(next, 10); }
        close() { this.closed = true; } };
      const S = await import('/static/js/core/state.js');
      const R = await import('/static/js/realtime/stream.js');
      S.beginRun('""" + JOB + """');
      const seen = [];
      R.configure({onEvent: (e) => seen.push(e.type), onTerminal() {}, onStatus() {}, onPollTrouble() {},
                   onPollRecovered() {}, onStreamTrouble() {}, onStreamRecovered() {}});
      const read = await R.replay('""" + JOB + """', 0);
      return {read, message: S.get.outcomeMessage(), seen};
    })()""")
    assert out["read"] is True, out
    assert out["message"] == "Your CAD was repaired", out
    assert out["seen"] == ["note"], out


def test_a_repair_only_plan_card_is_a_repair_plan_not_a_mesh_plan(live):
    from meshpipeline.application.intake_brief import repair_plan_rows
    plan = {"purpose": "structural", "engine": "gmsh", "mesh_fidelity": "medium", "user_notes": [],
            "repair_goal": "standalone", "repair_plan": repair_plan_rows(),
            "proceed_ask": "Here's the plan. Tell me any mesh requirements here, then say go or press Proceed."}
    out = live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      Stage.mount();
      Stage.brief(__PLAN__, async () => {}, null);
      const card = document.querySelector('.req-card');
      return {head: card.querySelector('.rc-h').textContent, text: card.textContent,
              keys: [...card.querySelectorAll('.rc-k')].map(k => k.textContent),
              bar: !!document.getElementById('plan-bar'), proceed: !!document.querySelector('.rc-go')};
    })()""".replace("__PLAN__", json.dumps(plan)))
    assert out["head"] == "Repair plan" and "Mesh plan" not in out["text"]
    assert out["keys"] == ["What we'll check", "What we may change", "Review", "You get"]
    assert "Engine" not in out["keys"] and "gmsh" not in out["text"].lower()
    assert "0.1 mm" in out["text"] and "No mesh is made" in out["text"]
    # its Proceed is the live card's, above the chat box: none on the card, no plan bar
    assert out["proceed"] is False and out["bar"] is False, out
    assert_clean(live, "the repair plan card")
