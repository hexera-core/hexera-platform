# Responsibility: Verify package 02's chat pieces in a real browser, in the page a user is served: a build card draws
#   its rows with the failed word only on a failed check, "N more" and at most two buttons; step lines show when three
#   or fewer and fold into one line that opens when more; the answer and the "About" line; Send during a turn queues
#   the message (greyed, in place) and it goes after the turn, in order; Send now stops the turn and sends; Stop stops.
#   Screenshots at 1280, 1440, 1920 and 2560 px when FEATURE_SHOTS names a folder.
# Boundaries: the modules are loaded into the served page (ui/js/workspace/chat/*); the registry's `chat` is stood in
#   for by a small double with the same names (the frame's own wiring is checked with the seam, test_ws_chat_flow.py).
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.ui

CARD = {"kind": "build", "ref": 6, "title": "Build #6 · Notes",
        "rows": [["Worst shape", "0.08 (limit 0.10)", "failed"], ["Cells", "8.1 M"], ["Layer cover", "97.2 %"],
                 ["Time", "11 min"]],
        "more": 2, "buttons": ["open_outputs", "show_in_viewer"]}
STEP = {"kind": "step", "ref": 14, "title": "Build #14 · Boundary layers",
        "rows": [["Time", "4 min"], ["Layers", "8"], ["First layer", "0.012 mm"]], "more": 0,
        "buttons": ["show_in_viewer"]}
LONG = {"kind": "build", "ref": 9, "title": "Build #9 · Passed", "rows": [
    # (long enough to be cut in any font the machine has: a narrow fallback font fits 70 characters in the card)
    ["Fewest cells across a wall in the thinnest rib of the left bracket arm, counted where the arm meets the mounting plate", "3"], ["Cells", "123 M"]],
    "more": 0, "buttons": []}

LOAD = """(async () => {
  const fc = await import('/static/js/workspace/chat/fact_card.js');
  const sl = await import('/static/js/workspace/chat/step_lines.js');
  const ct = await import('/static/js/workspace/chat/controls.js');
  window.__X = {fc, sl, ct};
  if (!document.querySelector('link[href$="ws_chat.css"]')) {
    const l = document.createElement('link'); l.rel = 'stylesheet'; l.href = '/static/css/ws_chat.css';
    document.head.appendChild(l); await new Promise((r) => { l.onload = r; l.onerror = r; });
  }
  const cc = document.getElementById('cc'); cc.innerHTML = '';
  return true;
})()"""

# the registry's chat, stood in for: a send draws the user's bubble and runs a turn until finish() or a stop
CHAT = """(() => {
  const host = () => { let h = document.getElementById('chat-controls'); const b = document.getElementById('send-btn');
    if (!h && b) { h = document.createElement('div'); h.id = 'chat-controls'; h.style.display = 'contents';
      b.insertAdjacentElement('beforebegin', h); } return h; };
  const c = {state: 'idle', fns: [], intercepts: [], sent: [], stops: 0,
    send(text, {context} = {}) { this.sent.push([text, context || null]);
      const g = document.createElement('div'); g.className = 'im user';
      g.innerHTML = '<div class="who">You</div><div class="bub"></div>'; g.querySelector('.bub').textContent = text;
      document.getElementById('cc').appendChild(g); this.set('running'); return Promise.resolve({}); },
    turnRunning() { return this.state === 'running'; },
    onTurnState(fn) { this.fns.push(fn); },
    stopTurn() { this.stops += 1; setTimeout(() => this.set('idle'), 60); return Promise.resolve({ok: true}); },
    interceptSend(fn) { this.intercepts.push(fn); },
    controlsHost: host,
    set(s) { this.state = s; this.fns.forEach((f) => f(s)); },
    // what composer.js does with typed words: a package may take them, else they are sent
    typed(text) { if (this.intercepts.some((f) => f(text) === true)) return 'taken'; this.send(text); return 'sent'; },
  };
  const inp = document.getElementById('chat-input'); inp.disabled = false;
  document.getElementById('send-btn').disabled = false;
  // (the page's own chat package mounted its controls on the real chat; these parts tests drive their own)
  document.querySelectorAll('.wsx-ctl').forEach((e) => e.remove());
  window.__CHAT = c;
  window.__CTL = __X.ct.mountControls({chat: c, getContext: () => ({build: 6}), currentPart: () => ({sid: 's'}),
    stopStudy: () => Promise.resolve({ok: true}), input: () => inp, list: () => document.getElementById('cc')});
  return !!window.__CTL;
})()"""


def _load(live):
    assert live.evaluate(LOAD)


def _card(live, card):
    return live.evaluate(f"""(() => {{
      const el = document.createElement('div'); el.className = 'im assistant im-card';
      document.getElementById('cc').appendChild(el); __X.fc.renderFactCard(el, {json.dumps(card)});
      return [...el.querySelectorAll('.wsx-row')].map((r) => [r.querySelector('dt').textContent,
        r.querySelector('dd').textContent]);
    }})()""")


def test_a_build_card_draws_its_rows_its_more_and_two_buttons(live):
    _load(live)
    rows = _card(live, CARD)
    assert rows == [["Worst shape", "0.08 (limit 0.10) failed"], ["Cells", "8.1 M"], ["Layer cover", "97.2 %"],
                    ["Time", "11 min"]]
    got = live.evaluate("""(() => { const c = document.querySelector('.wsx-card');
      const red = getComputedStyle(document.documentElement).getPropertyValue('--danger').trim();
      const p = document.createElement('span'); p.style.color = red; document.body.appendChild(p);
      const want = getComputedStyle(p).color; p.remove();
      return {title: c.querySelector('.wsx-title').textContent, more: c.querySelector('.wsx-more').textContent,
        moreButton: c.querySelector('.wsx-more').dataset.button || null,
        buttons: [...c.querySelectorAll('.wsx-btn')].map((b) => [b.dataset.button, b.textContent]),
        failRed: getComputedStyle(c.querySelector('.wsx-fail')).color === want,
        valueNotRed: getComputedStyle(c.querySelector('.wsx-row dd')).color !== want,
        cellsNotRed: getComputedStyle(c.querySelectorAll('.wsx-row dd')[1]).color !== want}; })()""")
    assert got["title"] == "Build #6Notes"
    assert got["more"] == "2 more" and got["moreButton"] == "more"
    assert got["buttons"] == [["open_outputs", "Open outputs"], ["show_in_viewer", "Show in Viewer"]]
    assert got["failRed"] and got["valueNotRed"] and got["cellsNotRed"]   # status colour only on the failed word


def test_a_long_label_is_cut_with_its_whole_text_in_the_tooltip(live):
    _load(live)
    _card(live, LONG)
    # the card just drawn (the page may hold earlier tests' cards)
    got = live.evaluate("""(() => { const dt = [...document.querySelectorAll('.wsx-card')].at(-1).querySelector('.wsx-row dt');
      return {cut: dt.scrollWidth > dt.clientWidth, tip: dt.title,
              inside: dt.closest('.wsx-card').scrollWidth <= dt.closest('.wsx-card').clientWidth}; })()""")
    assert got["cut"] and got["tip"].startswith("Fewest cells across") and got["inside"]


def test_three_steps_show_and_more_fold_into_one_line_that_opens(live):
    _load(live)
    got = live.evaluate("""(() => {
      const a = document.createElement('div'); a.className = 'im assistant';
      a.innerHTML = '<div class="who">Hexera</div><div class="txt md">Here.</div>';
      const b = a.cloneNode(true); document.getElementById('cc').append(a, b);
      __X.sl.drawSteps(a, ['Read the part', 'Looked at the builds', 'Read the plan']);
      __X.sl.drawSteps(b, ['Read the part', 'Looked at the builds', 'Read the plan', 'Measured the element sizes',
                           'Looked at the worst elements']);
      __X.sl.drawSteps(b, ['again']);   // once only
      const f = b.querySelector('details.wsx-fold');
      const before = f.open;
      const shown = (el) => [...el.querySelectorAll('.wsx-step')].filter((s) => s.checkVisibility()).length;
      return {a: shown(a), aFold: !!a.querySelector('details'), summary: f.querySelector('summary').textContent,
              before, bShown: shown(b), stepsAboveWords: b.querySelector('.wsx-steps').nextElementSibling.className,
              count: b.querySelectorAll('.wsx-steps').length};
    })()""")
    assert got["a"] == 3 and not got["aFold"]
    assert got["summary"] == "Read the part · 4 more" and got["before"] is False and got["bShown"] == 0
    assert got["stepsAboveWords"] == "txt md" and got["count"] == 1
    live.evaluate("document.querySelectorAll('details.wsx-fold summary')[0].click()")
    assert live.evaluate("[...document.querySelectorAll('details.wsx-fold .wsx-step')]"
                         ".filter((s) => s.checkVisibility()).length") == 5


def test_the_answer_and_the_about_line_are_said_in_words(live):
    _load(live)
    assert live.evaluate("__X.sl.aboutWords({build: 14, step: 'Volume & layers', input: 'growth'})") == \
        "About #14 · Volume & layers · growth"
    assert live.evaluate("__X.sl.aboutWords({version: 'v_9c41', study: 'st_41'})") == "About the version"
    assert live.evaluate("__X.sl.aboutWords({})") == ""
    assert "Best shape" in live.evaluate("__X.sl.answeredHtml('Best shape')")
    assert live.evaluate("__X.sl.answeredHtml(null)") == ""


def test_send_during_a_turn_queues_and_goes_after_it_in_order(live):
    _load(live)
    assert live.evaluate(CHAT)
    live.evaluate("__CHAT.typed('first')")                      # idle: sent at once, a turn starts
    assert live.evaluate("__CHAT.sent.length") == 1
    assert live.evaluate("!document.querySelector('.wsx-stop').hidden")
    assert live.evaluate("__CHAT.typed('second')") == "taken"
    assert live.evaluate("__CHAT.typed('third')") == "taken"
    q = live.evaluate("[...document.querySelectorAll('#cc .wsx-queued .bub')].map((b) => b.textContent)")
    assert q == ["second", "third"]
    assert float(live.evaluate("getComputedStyle(document.querySelector('.wsx-queued')).opacity")) < 1
    assert live.evaluate("document.querySelector('#cc').lastElementChild.classList.contains('wsx-queued')")
    live.evaluate("__CHAT.set('idle')")                         # the turn ends: the first queued one goes
    live.wait_for("__CHAT.sent.length === 2", timeout=3, what="the queued message sent")
    assert live.evaluate("__CHAT.sent[1]") == ["second", {"build": 6}]
    assert live.evaluate("document.querySelectorAll('#cc .wsx-queued').length") == 1   # third waits its turn
    live.evaluate("__CHAT.set('idle')")
    live.wait_for("__CHAT.sent.length === 3", timeout=3, what="the next queued message sent")
    assert live.evaluate("__CHAT.sent.map((s) => s[0])") == ["first", "second", "third"]
    assert live.evaluate("document.querySelectorAll('#cc .wsx-queued').length") == 0


def test_a_queued_message_can_be_taken_back(live):
    _load(live)
    live.evaluate(CHAT)
    live.evaluate("__CHAT.typed('first'); __CHAT.typed('never mind')")
    live.evaluate("document.querySelector('.wsx-unqueue').click()")
    live.evaluate("__CHAT.set('idle')")
    live.settle(0.3)
    assert live.evaluate("__CHAT.sent.map((s) => s[0])") == ["first"]


def test_send_now_stops_the_turn_and_sends(live):
    _load(live)
    live.evaluate(CHAT)
    live.evaluate("__CHAT.typed('first')")
    assert live.evaluate("document.querySelector('.wsx-now').hidden")          # no words: no Send now
    live.evaluate("const i = document.getElementById('chat-input'); i.value = 'stop and do this';"
                  "i.dispatchEvent(new Event('input', {bubbles: true}))")
    assert not live.evaluate("document.querySelector('.wsx-now').hidden")
    live.evaluate("document.querySelector('.wsx-now').click()")
    assert live.evaluate("document.getElementById('chat-input').value") == ""
    live.wait_for("__CHAT.sent.length === 2", timeout=3, what="Send now's message")
    assert live.evaluate("__CHAT.stops") == 1
    assert live.evaluate("__CHAT.sent[1][0]") == "stop and do this"


def test_stop_stops_the_turn_and_says_so_until_it_has(live):
    _load(live)
    live.evaluate(CHAT)
    live.evaluate("__CHAT.typed('first')")
    live.evaluate("document.querySelector('.wsx-stop').click()")
    assert live.evaluate("document.querySelector('.wsx-stop span').textContent") == "Stopping…"
    live.wait_for("__CHAT.state === 'idle' && document.querySelector('.wsx-stop').hidden", timeout=3,
                  what="Stop to end the turn and go")
    assert live.evaluate("__CHAT.stops") == 1


def test_stop_stops_a_running_study_when_no_turn_runs(live):
    _load(live)
    live.evaluate(CHAT)
    live.evaluate("window.__stopped = []; __CTL.setStudy({id: 'st_41', status: 'running'})")
    assert not live.evaluate("document.querySelector('.wsx-stop').hidden")
    assert live.evaluate("document.querySelector('.wsx-stop').getAttribute('aria-label')") == "Stop the study"
    live.evaluate("__CTL.setStudy({id: 'st_41', status: 'stopped'})")
    assert live.evaluate("document.querySelector('.wsx-stop').hidden")


# ------------------------------------------------------------------------------------------------- the pictures
SCENE = """(() => {
  const cc = document.getElementById('cc'); cc.innerHTML = '';
  const u = document.createElement('div'); u.className = 'im user';
  u.innerHTML = '<div class="who">You</div>' + __X.sl.aboutHtml({build: 6}) + '<div class="bub">show me the worst build</div>';
  const a = document.createElement('div'); a.className = 'im assistant';
  a.innerHTML = '<div class="who">Hexera</div><div class="txt md"><p>#6 has the lowest worst shape of the four: 0.08, '
    + 'under the 0.10 limit. #9 is close behind with 0.21 and fewer cells.</p></div>';
  cc.append(u, a);
  __X.sl.drawSteps(a, ['Looked at builds #6, #9, #14', 'Read the checks', 'Compared the worst shapes',
                       'Opened the Viewer']);
  for (const card of __CARDS__) { const el = document.createElement('div'); el.className = 'im assistant im-card';
    cc.appendChild(el); __X.fc.renderFactCard(el, card); }
  const q = document.createElement('div'); q.className = 'im assistant';
  q.innerHTML = '<div class="who">Hexera</div><div class="txt md"><p>Should the study aim for fewest cells or best shape?</p></div>'
    + __X.sl.answeredHtml('Best shape');
  cc.appendChild(q);
  return true;
})()"""


def test_pictures_at_every_width(live):
    folder = os.environ.get("FEATURE_SHOTS")
    if not folder:
        pytest.skip("FEATURE_SHOTS names no folder")
    _load(live)
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    live.evaluate(SCENE.replace("__CARDS__", json.dumps([CARD, STEP, LONG])))
    live.evaluate(CHAT)
    live.evaluate("__CHAT.typed('show me the worst build'); __CHAT.typed('then plot shape against base size');"
                  "const i = document.getElementById('chat-input'); i.value = 'stop, compare #6 and #9';"
                  "i.dispatchEvent(new Event('input', {bubbles: true}));")
    live.evaluate("document.querySelector('details.wsx-fold').open = true")
    for w in (1280, 1440, 1920, 2560):
        live._send("Emulation.setDeviceMetricsOverride", {"width": w, "height": 900, "deviceScaleFactor": 1,
                                                          "mobile": False})
        live.settle(0.4)
        clipped = live.evaluate("""[...document.querySelectorAll('.wsx-card, .wsx-ctl, .wsx-steps')].filter((e) => {
          const r = e.getBoundingClientRect(); return r.width > 0 && (r.right > innerWidth + 0.5 || r.left < -0.5); }).length""")
        assert clipped == 0, f"something is cut off at {w} px"
        live.evaluate("document.getElementById('cc').lastElementChild.scrollIntoView({block: 'end'})")
        shot = live._send("Page.captureScreenshot", {"format": "png"})
        import base64
        (out / f"ws_chat_{w}.png").write_bytes(base64.b64decode(shot["data"]))
    live._send("Emulation.clearDeviceMetricsOverride", {})
